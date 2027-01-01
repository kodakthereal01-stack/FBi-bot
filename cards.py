"""Messages with a picture are one box: picture, divider, text, menu or buttons, divider, bottom picture.

Embeds can't do that, so these are sent as Discord "containers". Everything else stays a normal embed.
Use send() to post, edit() to change a message and swap() to change only the buttons under one.
"""
import re

import discord

import core
import pics
import pings

TEXT_LIMIT = 3900  # Discord allows 4000 characters in one container message


def _is_banner(e):
    return bool(e.image.url) and not (e.title or e.description or e.fields or e.thumbnail.url)


def _blocks(e):
    """The texts of one embed, in order."""
    out = [f"## {e.title}"] if e.title else []
    if e.description:
        out.append(e.description)
    out += [f"**{f.name}**\n{f.value}" for f in e.fields]
    if e.footer.text:
        out.append(f"-# {e.footer.text}")
    return out


def _rows(view):
    """The buttons and menus of a view, as rows that can sit inside a box."""
    rows, last, used = [], None, 0
    for item in sorted(view.children if view else (), key=lambda x: 9 if x.row is None else x.row):
        width = 1 if isinstance(getattr(item, "item", item), discord.ui.Button) else 5
        if not rows or item.row != last or used + width > 5:
            rows.append(discord.ui.ActionRow())
            last, used = item.row, 0
        rows[-1].add_item(item)
        used += width
    return rows


def _gallery(url):
    return discord.ui.MediaGallery(discord.MediaGalleryItem(url))


def _layout(out, view, content, controls_inside):
    layout = discord.ui.LayoutView(timeout=view.timeout if view else None)
    if view:
        layout.interaction_check = view.interaction_check
    budget = TEXT_LIMIT + 100 - len(content or "")

    def text(value):
        nonlocal budget
        value = value[:max(budget, 1)]
        budget -= len(value)
        return discord.ui.TextDisplay(value)

    if content:
        layout.add_item(discord.ui.TextDisplay(content))
    groups, banner = [], None
    for e in out:
        if _is_banner(e) and banner is None:
            banner = e
        else:
            groups.append((banner, e))
            banner = None
    if banner:
        groups.append((banner, None))
    rows = _rows(view)
    for n, (top, e) in enumerate(groups):
        items = [_gallery(top.image.url)] if top else []
        if e:
            blocks = [text(b) for b in _blocks(e)]
            if blocks and items:
                items.append(discord.ui.Separator())
            if e.thumbnail.url:  # the small picture sits beside the first texts (a section takes three)
                items.append(discord.ui.Section(*(blocks[:3] or [text("\u200b")]),
                                                accessory=discord.ui.Thumbnail(e.thumbnail.url)))
                blocks = blocks[3:]
            if len(blocks) > 6:  # many application answers: stay under Discord's component limit
                blocks = [discord.ui.TextDisplay("\n\n".join(b.content for b in blocks))]
            items += blocks
        if controls_inside and n == len(groups) - 1:
            items += rows
        if e and e.image.url:
            if items:
                items.append(discord.ui.Separator())
            items.append(_gallery(e.image.url))
        layout.add_item(discord.ui.Container(*items))
    if not controls_inside or not groups:
        for row in rows:
            layout.add_item(row)
    return layout


def _wanted(out):
    """A box for messages with a picture, unless there is too much text for one."""
    size = sum(len(b) for e in out for b in _blocks(e))
    return any(e.image.url for e in out) and size <= TEXT_LIMIT


def send(out, view=None, content=None, allowed_mentions=None, controls_inside=True):
    """Keyword arguments for send(), send_message() and followup.send()."""
    kwargs = {"files": pics.files(out)}
    roles, box = getattr(out, "pings", []), _wanted(out)
    # text in a box can ping (embeds can't), so only the mentions meant as a ping are allowed
    if box or roles:
        quiet = allowed_mentions is core.NO_PINGS  # nothing in the content pings, only the message's own roles
        users = [] if quiet else re.findall(r"<@!?(\d+)>", content or "")
        meant = [] if quiet else pings.found(content)
        content = _with_pings(content, roles)
        allowed_mentions = discord.AllowedMentions(
            everyone=False, replied_user=False,
            users=[discord.Object(int(x)) for x in dict.fromkeys(users)],
            roles=[discord.Object(x) for x in dict.fromkeys(meant + roles)])
    if box:
        kwargs["view"] = _layout(out, view, content, controls_inside)
    else:
        kwargs["embeds"] = out
        if view:
            kwargs["view"] = view
        if content is not None:
            kwargs["content"] = content
    if allowed_mentions is not None:
        kwargs["allowed_mentions"] = allowed_mentions
    return kwargs


def _with_pings(content, roles):
    """The content with a line mentioning the roles that aren't in it yet."""
    line = " ".join(f"<@&{x}>" for x in roles if x not in pings.found(content))
    return "\n".join(t for t in (line, content) if t) or None


def _is_box(message):
    return bool(message) and message.flags.components_v2


def edit(message, out, view=None, content=None, controls_inside=True):
    """Keyword arguments to replace a message. A box can't be turned back into an embed."""
    kwargs = {"attachments": pics.files(out), "view": view}
    if _is_box(message) or _wanted(out):
        content = _with_pings(content, getattr(out, "pings", []))
        kwargs.update(view=_layout(out, view, content, controls_inside), embeds=[], content=None,
                      allowed_mentions=core.NO_PINGS)
    else:
        kwargs["embeds"] = out
        if content is not None:
            kwargs["content"] = content
    return kwargs


def read(message):
    """The embeds a message was made from, and the text above them."""
    if not _is_box(message):
        return pics.restore(message.embeds), message.content or None
    out, content = [], None
    for top in message.components:
        if isinstance(top, discord.components.TextDisplay):
            content = top.content
        if not isinstance(top, discord.components.Container):
            continue
        e, texts, banner = discord.Embed(), [], None
        for child in top.children:
            if isinstance(child, discord.components.MediaGalleryComponent):
                url = child.items[0].media.url
                if texts or e.thumbnail.url:
                    e.set_image(url=url)
                else:
                    banner = url
            elif isinstance(child, discord.components.SectionComponent):
                texts += [t.content for t in child.children]
                e.set_thumbnail(url=child.accessory.media.url)
            elif isinstance(child, discord.components.TextDisplay):
                texts.append(child.content)
        if texts and texts[0].startswith("## "):
            title, _, rest = texts[0][3:].partition("\n")
            e.title = title
            texts[:1] = [rest] if rest else []
        if texts and texts[-1].startswith("-# "):
            e.set_footer(text=texts.pop()[3:])
        e.description = "\n\n".join(t for t in texts if t != "\u200b") or None
        if banner:
            out.append(discord.Embed().set_image(url=banner))
        if e.title or e.description or e.image.url or e.thumbnail.url:
            out.append(e)
    return pics.restore(out), content


def swap(message, view):
    """Keyword arguments to change only the buttons and menus of a posted message."""
    if not _is_box(message):
        return {"view": view}
    out, content = read(message)
    return edit(message, out, view, content)
