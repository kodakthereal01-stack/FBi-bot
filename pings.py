"""Role pings. Mentions inside an embed never notify, so they are repeated in the text above the message.

Staff can write a role as a mention or as @Role Name (Discord's forms don't turn names into mentions).
Only text staff wrote is read, never what members typed into a warrant, LOA or application.
"""
import re

import core

MENTION = re.compile(r"<@&(\d+)>")


class Out(list):
    """The embeds of one message, plus the roles it should ping."""
    def __init__(self, embeds=(), pings=()):
        super().__init__(embeds)
        self.pings = list(dict.fromkeys(pings))

    def __add__(self, other):
        return Out([*self, *other], [*self.pings, *getattr(other, "pings", ())])


def guild_of(guild_id):
    return core.client.get_guild(guild_id) if core.client else None


def link(guild, text):
    """Turn "@Role Name" into a real role mention."""
    roles = {r.name.lower(): r.id for r in (guild.roles if guild else ())
             if not r.is_default() and r.name.lower() not in ("everyone", "here")}
    if not text or not roles:
        return text
    names = "|".join(re.escape(n) for n in sorted(roles, key=len, reverse=True))
    return re.sub(rf"(?<![\w<])@({names})(?!\w)", lambda m: f"<@&{roles[m[1].lower()]}>", text, flags=re.I)


def found(text):
    return [int(x) for x in MENTION.findall(text or "")]


def allowed(member, role_id):
    """For /say and /embed: only roles this person could ping themselves."""
    role = member.guild.get_role(role_id)
    return bool(role) and not role.is_default() and (role.mentionable or member.guild_permissions.mention_everyone)
