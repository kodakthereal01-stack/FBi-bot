"""Uploaded pictures: saved next to the database and attached to every message that shows them.

A stored picture is "file:<name>". Discord's own upload links expire, so the file itself is kept.
"""
import os
import uuid

import discord

import core

FOLDER = os.path.join(os.path.dirname(core.DB_PATH), "pictures")
TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
LIMIT = 8 * 1024 * 1024
LABELS = {"banner": "Picture ABOVE the text", "image": "Picture UNDER the text", "thumbnail": "Small corner picture",
          "inside_banner": "Picture at the top of new tickets"}


def url(value):
    """What to put in an embed for a stored picture, or "" if there is none."""
    if value and value.startswith("file:"):
        name = os.path.basename(value[5:])
        return f"attachment://{name}" if os.path.isfile(os.path.join(FOLDER, name)) else ""
    return value if core.good_url(value) else ""


def files(embeds):
    """The uploads these embeds point at. Call once per message: a File can only be sent once."""
    names = []
    for e in embeds:
        for link in (getattr(e, "banner", ""), e.image.url, e.thumbnail.url):
            if link and link.startswith("attachment://") and link[13:] not in names:
                names.append(link[13:])
    return [discord.File(os.path.join(FOLDER, n), filename=n) for n in names]


class Card(discord.Embed):
    """An embed that may carry a picture above its text.

    Embeds can only show pictures under the text, so such messages are sent as Discord "components" instead:
    one box with the picture on top, then the text and the buttons.
    """
    banner = ""


def texts(e):
    """The written parts of an embed, as one block of markdown."""
    parts = [f"## {e.title}" if e.title else "", e.description or ""]
    parts += [f"**{f.name}**\n{f.value}" for f in e.fields]
    if e.footer.text:
        parts.append(f"-# {e.footer.text}")
    return "\n".join(p for p in parts if p)


def line():
    return discord.ui.Separator()


def box(e):
    """One card: top picture, line, text. The bottom picture comes separately so it can go under the menu."""
    out = discord.ui.Container(accent_colour=e.colour)
    if getattr(e, "banner", ""):
        out.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(e.banner)))
    text = texts(e)
    if getattr(e, "banner", "") and text:
        out.add_item(line())
    if e.thumbnail.url and text:
        out.add_item(discord.ui.Section(discord.ui.TextDisplay(text), accessory=discord.ui.Thumbnail(e.thumbnail.url)))
    elif text:
        out.add_item(discord.ui.TextDisplay(text))
    if e.thumbnail.url and not text:
        out.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(e.thumbnail.url)))
    return out


def finish(out, e):
    """Put the bottom picture at the very end of a card."""
    if e.image.url:
        if out.children:
            out.add_item(line())
        out.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(e.image.url)))


class Layout(discord.ui.LayoutView):
    def __init__(self, content, embeds, view=None):
        super().__init__(timeout=view.timeout if view else None)
        self.source = view
        if content:
            self.add_item(discord.ui.TextDisplay(content))
        boxes = [box(e) for e in embeds]
        for n, (b, e) in enumerate(zip(boxes, embeds)):
            self.add_item(b)
            if n < len(boxes) - 1:
                finish(b, e)
        # buttons and dropdowns go at the bottom of the last box
        rows, width, last = [], 5, None
        for item in sorted(view.children if view else [], key=lambda x: 9 if x.row is None else x.row):
            size = item.width
            if not rows or width + size > 5 or (item.row is not None and item.row != last):
                rows.append(discord.ui.ActionRow())
                width = 0
            rows[-1].add_item(item)
            width, last = width + size, item.row
        for row in rows:
            (boxes[-1] if boxes else self).add_item(row)
        if boxes:
            finish(boxes[-1], embeds[-1])

    async def interaction_check(self, i):
        return await self.source.interaction_check(i) if self.source else True


def message(embeds, view=None, content=None, v2=False):
    """Keyword arguments for sending a message."""
    pictured = any(getattr(e, "banner", "") or (isinstance(e, Card) and e.image.url) for e in embeds)
    length = len(content or "") + sum(len(texts(e)) for e in embeds)
    if (pictured and length <= 3900) or v2:  # components allow less text than embeds
        return {"view": Layout((content or "")[:2000] or None, embeds, view), "files": files(embeds)}
    if pictured:  # too long for one box: the picture gets an embed of its own
        embeds = [x for e in embeds for x in
                  ([discord.Embed(color=e.colour).set_image(url=e.banner), e] if getattr(e, "banner", "") else [e])]
    out = {"embeds": embeds, "files": files(embeds)}
    if content:
        out["content"] = content
    if view:
        out["view"] = view
    return out


def update(old, embeds, view=None, content=None):
    """Keyword arguments for editing a message. A components message can never go back to embeds."""
    new = message(embeds, view, content, v2=old.flags.components_v2)
    out = {"attachments": new["files"], "view": new.get("view")}
    if isinstance(new.get("view"), Layout):
        return {**out, "content": None, "embeds": []}
    out["embeds"] = new["embeds"]
    if content is not None:
        out["content"] = content
    return out


def restore(embeds):
    """Point embeds read back from Discord at our uploads again, so editing doesn't show a picture twice."""
    for e in embeds:
        for link, put in ((e.image.url, e.set_image), (e.thumbnail.url, e.set_thumbnail)):
            name = (link or "").split("?")[0].rsplit("/", 1)[-1]
            if name and url(f"file:{name}"):
                put(url=url(f"file:{name}"))
    return embeds


async def save(attachment):
    kind = TYPES.get((attachment.content_type or "").split(";")[0])
    if not kind or attachment.size > LIMIT:
        raise ValueError(f"{attachment.filename}: use a PNG, JPG, GIF or WEBP picture up to 8 MB.")
    data = await attachment.read()
    os.makedirs(FOLDER, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{kind}"
    with open(os.path.join(FOLDER, name), "wb") as f:
        f.write(data)
    return f"file:{name}"


async def edit(i, **kwargs):
    """Edit the message a button or form belongs to, whether or not we already answered."""
    if i.response.is_done():
        await i.edit_original_response(**kwargs)
    else:
        await i.response.edit_message(**kwargs)


class Upload(discord.ui.Modal):
    """A form with one upload box per picture. done(i, changed) runs after the files are saved."""
    def __init__(self, keys, current, done):
        super().__init__(title="Pictures")
        self.done, self.boxes, self.remove = done, {}, None
        for key in keys:
            box = discord.ui.FileUpload(required=False, max_values=1)
            self.boxes[key] = box
            self.add_item(discord.ui.Label(text=LABELS[key], component=box,
                                           description="Has a picture. Upload to replace it." if current.get(key)
                                           else "No picture yet."))
        used = [k for k in keys if current.get(k)]
        if used:
            self.remove = discord.ui.Select(required=False, min_values=0, max_values=len(used), options=[
                discord.SelectOption(label=LABELS[k], value=k) for k in used])
            self.add_item(discord.ui.Label(text="Remove pictures", component=self.remove))

    async def on_submit(self, i):
        await i.response.defer()  # downloading can take longer than Discord waits
        changed = {k: "" for k in (self.remove.values if self.remove else [])}
        try:
            for key, box in self.boxes.items():
                if box.values:
                    changed[key] = await save(box.values[0])
        except (ValueError, OSError, discord.HTTPException) as error:
            text = str(error) if isinstance(error, ValueError) else "I couldn't save that picture. Try again."
            return await i.followup.send(text, ephemeral=True)
        await self.done(i, changed)
