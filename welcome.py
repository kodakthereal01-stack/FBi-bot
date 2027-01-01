"""Welcome messages and join roles."""
import discord

import cards
import core
import designs
from tickets import AdminView

DEFAULT = {"channel": None, "roles": [], "dm": False}


def settings(guild):
    return core.get_data(guild, "welcome", DEFAULT)


def welcome_embeds(member):
    return designs.render(member.guild.id, "welcome", user=member.mention,
                          name=discord.utils.escape_markdown(member.display_name), server=member.guild.name,
                          count=member.guild.member_count, avatar=member.display_avatar.url)


async def send_welcome(member):
    c = settings(member.guild.id)
    channel = member.guild.get_channel(c["channel"] or 0)
    for target in ([channel] if channel else []) + ([member] if c["dm"] else []):
        try:
            out = welcome_embeds(member)
            if target is member:
                out = list(out)  # roles can't be pinged in a DM
            await target.send(**cards.send(
                out, content=member.mention if target is channel else None,
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False)))
        except discord.HTTPException as error:
            print("Welcome error:", error)


async def on_join(member):
    if not core.module_on(member.guild.id, "welcome"):
        return
    for role_id in settings(member.guild.id)["roles"]:
        try:
            await member.add_roles(discord.Object(id=role_id), reason="Join role")
        except discord.HTTPException as error:
            print("Join role error (is the bot's role above it?):", error)
    await send_welcome(member)


def status(guild, members_intent=True):
    c = settings(guild)
    lines = [f"Welcome channel: {'<#%s>' % c['channel'] if c['channel'] else 'Not set'}",
             f"Join roles: {' '.join(f'<@&{r}>' for r in c['roles']) or 'None'}",
             f"Also DM new members: {'Yes' if c['dm'] else 'No'}"]
    if not members_intent:
        lines.append("\n⚠️ **Not working yet:** turn on **Server Members Intent** at "
                     "discord.com/developers/applications > your bot > Bot, then restart the bot.")
    return core.make_embed("👋 Welcome & join roles", "\n".join(lines))


class Dashboard(AdminView):
    def __init__(self, guild):
        super().__init__(timeout=900)
        channel = discord.ui.ChannelSelect(channel_types=[discord.ChannelType.text], placeholder="Welcome channel",
                                           min_values=0, row=0)
        channel.callback = lambda i: self.change(i, channel=channel.values[0].id if channel.values else None)
        roles = discord.ui.RoleSelect(placeholder="Roles given on join", min_values=0, max_values=10, row=1)

        async def chosen(i):
            bad = [r.name for r in roles.values if not r.is_assignable() or r.permissions.administrator]
            if bad:
                return await i.response.send_message(
                    f"I can't use: {', '.join(bad)}. The role must be below the bot's role and not an admin role.",
                    ephemeral=True)
            await self.change(i, roles=[r.id for r in roles.values])
        roles.callback = chosen
        self.add_item(channel)
        self.add_item(roles)

    async def change(self, i, **values):
        core.put_data(i.guild_id, "welcome", {**settings(i.guild_id), **values})
        await i.response.edit_message(embed=status(i.guild_id, i.client.intents.members), view=Dashboard(i.guild_id))

    @discord.ui.button(label="Edit welcome message", row=2)
    async def edit(self, i, button):
        await designs.open_editor(i, "welcome")

    @discord.ui.button(label="DM on/off", row=2)
    async def dm(self, i, button):
        await self.change(i, dm=not settings(i.guild_id)["dm"])

    @discord.ui.button(label="Test with me", style=discord.ButtonStyle.success, row=2)
    async def test(self, i, button):
        out = welcome_embeds(i.user)
        await i.response.send_message(**cards.send(out, content="Preview:"), ephemeral=True)
