"""Defaults for every setting, message and permission. All are editable from Discord and the dashboard."""

# key: (label, type, default, group)
SETTINGS = {
    "family_name": ("Family name", "text", "TGF | The Greco Family", "Identity"),
    "color": ("Embed colour (hex)", "color", "#8B0000", "Identity"),
    "footer": ("Embed footer", "text", "TGF | The Greco Family", "Identity"),
    "logo": ("Logo image URL (embed thumbnail)", "url", "", "Identity"),
    "timezone": ("Timezone", "text", "Europe/Copenhagen", "Identity"),
    "family_role": ("Greco Family role (gets deployment DMs)", "role", None, "Roles"),
    "high_roles": ("High Command roles", "roles", [], "Roles"),
    "low_roles": ("Low Command roles", "roles", [], "Roles"),
    "owner_roles": ("Extra Owner roles (server owner is always Owner)", "roles", [], "Roles"),
    "ranks": ("Rank roles (order follows the server's role list)", "roles", [], "Roles"),
    "verified_role": ("Role given on verification", "role", None, "Roles"),
    "announce_channel": ("Announcements channel", "channel", None, "Channels"),
    "promotion_channel": ("Promotions and demotions channel", "channel", None, "Channels"),
    "operation_channel": ("Operations and rallies channel", "channel", None, "Channels"),
    "log_channel": ("Staff log channel", "channel", None, "Channels"),
    "ack_hours_before": ("Deployment deadline: hours before start", "number", 0, "Deployments"),
    "reminder_minutes": ("Reminders: minutes before deadline (comma separated)", "text", "1440,180,30", "Deployments"),
    "infraction_expire_days": ("Infractions and warnings expire after days (0 = never)", "number", 0, "Discipline"),
    "strike_limit": ("Alert High Command at this many active strikes", "number", 3, "Discipline"),
    "blacklist_kick": ("Kick blacklisted users when they join", "bool", False, "Discipline"),
    "quota_deployments": ("Weekly quota: acknowledged deployments", "number", 1, "Quotas"),
    "quota_messages": ("Weekly quota: messages", "number", 0, "Quotas"),
    "quota_voice": ("Weekly quota: voice minutes", "number", 0, "Quotas"),
}

# key: (title, text, placeholders)
TEMPLATES = {
    "deploy_dm": ("🚨 Deployment: {title}",
                  "{details}\n\n**Starts:** {starts}\n**Host:** {host}\n**Acknowledge before:** {deadline}\n\n"
                  "React with ✅ (or press **Acknowledge**) to confirm you have seen this and will take part.",
                  "title details starts deadline host"),
    "deploy_reminder": ("⏰ Reminder: {title}",
                        "You have not acknowledged this deployment yet.\n**Starts:** {starts}\n"
                        "**Deadline:** {deadline}\nReact with ✅ on this message or press a button.",
                        "title details starts deadline host"),
    "deploy_update": ("✏️ Deployment updated: {title}",
                      "{details}\n\n**Starts:** {starts}\n**Deadline:** {deadline}", "title details starts deadline host"),
    "deploy_cancel": ("🛑 Deployment cancelled: {title}", "This deployment has been cancelled.", "title host"),
    "deploy_review": ("📋 Review: {title}",
                      "{count} member(s) did not acknowledge. Pick each one and choose **Infract**, **Exempt** or "
                      "**Dismiss**. Nobody gets an infraction unless you confirm it.\n\n{list}", "title count list"),
    "record_dm": ("⚠️ You received a {kind}", "**Reason:** {reason}\n**Issued by:** {by}\n**Record:** #{id}",
                  "kind reason by id"),
    "record_removed_dm": ("✅ A {kind} was removed", "Record #{id} no longer counts.", "kind by id"),
    "promotion": ("🎖️ Promotion", "{user} has been promoted\n{old} → **{new}**\n**Reason:** {reason}\nBy {by}",
                  "user old new reason by"),
    "demotion": ("📉 Demotion", "{user} has been demoted\n{old} → **{new}**\n**Reason:** {reason}\nBy {by}",
                 "user old new reason by"),
    "award": ("🏅 Award", "{user} received **{name}**\n{reason}", "user name reason by"),
    "operation": ("🗂️ Operation: {name}", "{details}\n\n**Time:** {starts}\n**Host:** {host}\n**Status:** {status}",
                  "name details starts host status"),
    "rally": ("📣 Rally: {title}", "{details}\n\n**Host:** {host}\n**Yes:** {yes}/{needed}  **No:** {no}\n"
              "**Status:** {status}", "title details host yes no needed status"),
    "verify": ("✅ Verification", "Press the button to verify and join {family}.", "family"),
    "loa_decision": ("📅 Leave request {status}", "{start} to {end}\nDecided by {by}", "status start end by"),
}

LEVELS = {0: "Member", 1: "Low Command", 2: "High Command", 3: "Owner"}

# action: (label, minimum level)
PERMISSIONS = {
    "dashboard": ("Open the dashboard", 1),
    "deployment": ("Create, edit, cancel and end deployments", 1),
    "deployment_review": ("Review any host's non-responders", 2),
    "warn": ("Issue warnings", 1),
    "infraction": ("Issue infractions", 2),
    "strike": ("Issue strikes", 2),
    "record_remove": ("Remove infractions, warnings and strikes", 2),
    "records_view": ("View other members' records", 1),
    "promote": ("Promote and demote", 2),
    "message": ("Send messages and embeds", 1),
    "announcement": ("Send announcements", 2),
    "dm": ("DM a member", 2),
    "broadcast": ("DM the whole family", 2),
    "operation": ("Manage operations", 1),
    "rally": ("Manage rallies", 1),
    "loa_decide": ("Approve or deny leave", 2),
    "blacklist": ("Manage the blacklist", 2),
    "blacklist_view": ("View the blacklist", 1),
    "notes": ("Read and write staff notes", 2),
    "recruit": ("Manage recruitment", 1),
    "award": ("Give and remove awards", 2),
    "roles": ("Add and remove member roles", 2),
    "activity_view": ("View activity and quotas", 1),
    "logs": ("View the audit log", 2),
    "templates": ("Edit message templates", 3),
    "settings": ("Change settings", 3),
    "permissions": ("Change permissions", 3),
}
