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
        for link in (e.image.url, e.thumbnail.url):
            if link and link.startswith("attachment://") and link[13:] not in names:
                names.append(link[13:])
    return [discord.File(os.path.join(FOLDER, n), filename=n) for n in names]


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
