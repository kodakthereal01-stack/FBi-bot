"""See any message or panel the way members will see it, without posting it."""
import discord

import applications
import designs
import tickets
from tickets import AdminView

PANELS = {"ticket": "Ticket panel", "ticket_inside": "Inside a new ticket", "application": "Application panel"}


async def panel(i, which):
    if which == "application":
        c = applications.load(i.guild_id)
        out = tickets.with_pictures(c, applications.embed(c))
        view = applications.panel_view(c) if c["types"] else None
    else:
        c = tickets.load(i.guild_id)
        if which == "ticket":
            out = tickets.panel_embeds(c)
            view = tickets.panel_view(c) if c["options"] else None
        else:
            label = c["options"][0]["label"] if c["options"] else "Ticket"
            main = discord.Embed(title=label, description=c["welcome"], color=int(c["color"], 16))
            out = tickets.with_pictures(c, main, "inside_banner")
            view = tickets.CloseView(i.guild_id)
    await designs.show(i, None, out, view)


class Menu(AdminView):
    def __init__(self):
        super().__init__(timeout=900)
        keys = list(designs.DEFAULTS)
        for row, start in enumerate(range(0, len(keys), 25)):  # Discord allows 25 options per dropdown
            messages = discord.ui.Select(placeholder="Preview a message" + (" (more)" if start else ""), row=row,
                                         options=[discord.SelectOption(label=designs.DEFAULTS[k]["name"], value=k)
                                                  for k in keys[start:start + 25]])
            messages.callback = lambda i, m=messages: designs.preview(i, m.values[0])
            self.add_item(messages)
        panels = discord.ui.Select(placeholder="Preview tickets and applications", row=2, options=[
            discord.SelectOption(label=v, value=k) for k, v in PANELS.items()])
        panels.callback = lambda i: panel(i, panels.values[0])
        self.add_item(panels)
