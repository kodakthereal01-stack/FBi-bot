"""Dashboard page: who can use which / command."""
import discord
from discord import app_commands

import core
from tickets import AdminView


def command_names(tree):
    return [c.qualified_name for c in tree.walk_commands()
            if not isinstance(c, app_commands.Group) and c.name != "dashboard"]


def status(guild, names):
    r = core.rules(guild)
    certified = f"<@&{r['certified']}>" if r["certified"] else "Not set (no extra requirement)"
    lines = [f"**Certified FBI role:** {certified}",
             "Needed for every / command. Administrators can always use everything.", ""]
    for name in names:
        roles = r["commands"].get(name)
        lines.append(f"`/{name}`: {' '.join(f'<@&{x}>' for x in roles) if roles else 'default'}")
    lines += ["", "default = the Agent/Command roles from Features & roles."]
    return core.make_embed("🔒 Command access", "\n".join(lines))


class Dashboard(AdminView):
    def __init__(self, guild, names, picked=()):
        super().__init__(timeout=900)
        self.names, self.picked = names, list(picked)
        r = core.rules(guild)
        role = discord.SelectDefaultValueType.role

        def defaults(ids):
            return [discord.SelectDefaultValue(id=x, type=role) for x in ids]

        certified = discord.ui.RoleSelect(placeholder="Certified FBI role", min_values=0, row=0,
                                          default_values=defaults([r["certified"]] if r["certified"] else []))
        certified.callback = lambda i: self.save(i, certified=certified.values[0].id if certified.values else None)
        self.add_item(certified)

        # Discord allows 25 options per dropdown; rows 1 and 3 hold the commands
        for row, start in zip((1, 3), range(0, len(names), 25)):
            part = names[start:start + 25]
            commands = discord.ui.Select(placeholder="1. Choose commands" if row == 1 else "1. More commands",
                                         row=row, max_values=len(part), options=[
                discord.SelectOption(label=f"/{n}", value=n, default=n in self.picked) for n in part])
            commands.callback = lambda i, s=commands: self.show(i, s.values)
            self.add_item(commands)

        if self.picked:
            # prefill only when every chosen command has the same roles
            chosen = [r["commands"].get(n, []) for n in self.picked]
            same = chosen[0] if all(x == chosen[0] for x in chosen) else []
            roles = discord.ui.RoleSelect(placeholder="2. Roles that can use them (empty = default)",
                                          min_values=0, max_values=5, row=2, default_values=defaults(same))
            roles.callback = lambda i: self.save(i, roles=[x.id for x in roles.values])
            self.add_item(roles)

    async def save(self, i, **change):
        r = core.rules(i.guild_id)
        if "certified" in change:
            r["certified"] = change["certified"]
        else:
            for name in self.picked:
                r["commands"].pop(name, None)
                if change["roles"]:
                    r["commands"][name] = change["roles"]
        core.put_data(i.guild_id, "access", r)
        await self.show(i, self.picked)

    async def show(self, i, picked):
        await i.response.edit_message(embed=status(i.guild_id, self.names),
                                      view=Dashboard(i.guild_id, self.names, picked))
