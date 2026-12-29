"""Make sure every command, button and form gets an answer.

Discord shows "The application did not respond" when nothing answers within 3 seconds. This covers the three ways
that happens: a menu nothing listens to any more, a slow action, and a crash.
"""
import asyncio

import discord

SLOW = 2.0  # seconds before we tell Discord "working on it"
OLD = "That menu is from before the bot restarted. Run the command again, or ask an admin to post the panel again."
BROKE = "Something went wrong. Check the bot can access the channel, then try again."


async def tell(i, text):
    """Say something privately, whether or not the interaction was already answered. Never raises."""
    try:
        send = i.followup.send if i.response.is_done() else i.response.send_message
        await send(text, ephemeral=True)
    except discord.HTTPException as error:
        print("Could not answer:", repr(error),
              "(if this keeps happening, make sure only one copy of the bot is running)")


def listening(client, i):
    """Is any code still waiting for this button, dropdown or form?"""
    if i.type not in (discord.InteractionType.component, discord.InteractionType.modal_submit):
        return True
    store = client._connection._view_store
    custom_id = i.data.get("custom_id")
    if i.type is discord.InteractionType.modal_submit:
        return custom_id in store._modals
    if any(pattern.fullmatch(custom_id) for pattern in store._dynamic_items):
        return True
    key = (i.data.get("component_type"), custom_id)
    ids = [i.message.id if i.message else None, None]
    return any(key in store._views.get(x, {}) for x in ids)


def _lock(i):
    return i.extras.setdefault("answer_lock", asyncio.Lock())


async def watch(client, i):
    if i.type is discord.InteractionType.autocomplete:
        return
    if not listening(client, i):
        return await tell(i, OLD)
    await asyncio.sleep(SLOW)
    async with _lock(i):
        if i.response.is_done():
            return
        try:
            if i.type is discord.InteractionType.component:
                await i.response.defer_now()  # not defer(): that one waits for the lock we hold
            else:
                await i.response.defer_now(ephemeral=True, thinking=True)
            i.extras["late"] = True
        except discord.HTTPException as error:
            print("Could not answer in time:", repr(error))


def install():
    """After a slow action was put on hold, send its answer the way Discord then expects."""
    response = discord.InteractionResponse
    if getattr(response, "_safe", False):
        return
    send, edit, defer = response.send_message, response.edit_message, response.defer

    async def send_message(self, content=None, **kwargs):
        i = self._parent
        async with _lock(i):
            if not i.extras.get("late"):
                return await send(self, content, **kwargs)
            kwargs.pop("delete_after", None)
            if content is not None:
                kwargs["content"] = content
            return await i.followup.send(**kwargs)

    async def edit_message(self, **kwargs):
        i = self._parent
        async with _lock(i):
            if not i.extras.get("late"):
                return await edit(self, **kwargs)
            return await i.edit_original_response(**kwargs)

    async def defer_once(self, **kwargs):
        i = self._parent
        async with _lock(i):
            if not i.extras.get("late"):
                return await defer(self, **kwargs)

    response.send_message, response.edit_message, response.defer = send_message, edit_message, defer_once
    response.defer_now = defer
    response._safe = True

    async def view_error(self, i, error, item):
        print("Error:", type(self).__name__, repr(error))
        await tell(i, BROKE)

    async def modal_error(self, i, error):
        print("Error:", type(self).__name__, repr(error))
        await tell(i, BROKE)

    discord.ui.View.on_error = discord.ui.LayoutView.on_error = view_error
    discord.ui.Modal.on_error = modal_error
