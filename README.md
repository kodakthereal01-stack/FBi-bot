# FBI Roleplay Discord Bot

Shifts with breaks and a weekly quota, deployment votes, warrants, LOA, callsigns, welcome messages and join roles, an embed maker, tickets and applications. Configured with `/dashboard`.

- `/shift panel`, `/callsign panel`: post a panel with buttons or a dropdown.
- `/deployment vote`, `/deployment start`, `/deployment end`
- `/embed`: embed maker that sends to a channel or DM. `/say`: plain message to a channel or DM.
- `/dashboard` > Command access: the Certified FBI role needed for every `/` command, and which roles can use each command. Buttons that do the same thing follow the same rule. Administrators can always use everything.
- `/dashboard` > Messages & pictures: edit text, colors, pictures and buttons. **Preview** shows anything before you post it.
- A message with a picture is one box: top picture, text, menu or buttons, bottom picture ("Picture UNDER the text").
- `/dashboard` > Promotions: rank roles, the rank from which promotions are handpicked, channel, day and time (default Friday 20:00 Copenhagen), list format. The quota week restarts at that time.
- `/promote` (or `/promotion handpick`): promote someone yourself, with an optional reason on `/promote`.
- `/infract`: give a Warning, Strike, Suspension, Demotion or Termination. It moves the member one rank down (ranks from `/dashboard` > Promotions; the lowest rank stays), is saved and is posted in the channel you use it in.
- `/dashboard` > Shifts & quota: on-duty role, and the channels for shift start and end posts.
- Welcome messages and join roles need **Server Members Intent** (Developer Portal > your bot > Bot).
- Pictures are uploaded as files (PNG, JPG, GIF or WEBP, up to 8 MB) from each Pictures button.
- On Railway, attach a volume to the service, or settings are lost on every redeploy.

## Setup
1. Install Python 3.10+ (on Windows, tick "Add Python to PATH").
2. Create a bot in the [Discord Developer Portal](https://discord.com/developers/applications) and copy its token.
3. Download this repository (Code > Download ZIP) and extract it.
4. Windows: double-click `start.bat`. Mac/Linux: `sh start.sh`.
5. Paste your token when asked, then open the printed invite link.
6. Type `/dashboard` in Discord (administrators only).

**Never upload `.env` (your token) or `fbi_v2.db` (your data).**
The bot is only online while the program is running.
