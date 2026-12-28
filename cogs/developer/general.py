from __future__ import annotations

import asyncio
import importlib
from contextlib import redirect_stdout
from inspect import getsource
from io import BytesIO, StringIO
from textwrap import dedent
from traceback import format_exception
from typing import TYPE_CHECKING, Annotated, Optional, Self, cast

import discord
import jishaku
import jishaku.codeblocks
import jishaku.repl
from asyncpg import UniqueViolationError
from discord.ext import commands

from config import ANILIST_ID, DBL, TOP_GG
from utils import BaseCog, BaseView, GenericError, Page, PrimaryEmbed, SecretView, SuccessEmbed, encrypt

if TYPE_CHECKING:
    from bot import Harmony
    from cogs.anime import AniList
    from utils import Context


class TokenModal(discord.ui.Modal, title="Developer Token Insertion"):
    token = discord.ui.TextInput[Self](label="Token", style=discord.TextStyle.paragraph)

    async def on_submit(self, interaction: discord.Interaction[Harmony]):
        await interaction.response.send_message("Continuing...", ephemeral=True)
        self.stop()


class General(BaseCog):
    def __init__(self, bot: Harmony) -> None:
        super().__init__(bot)

    @commands.command(aliases=["e"])
    async def eval(
        self, ctx: Context, *, code: Annotated[jishaku.codeblocks.Codeblock, jishaku.codeblocks.codeblock_converter]
    ):
        buf = StringIO()
        with redirect_stdout(buf) as out:
            await ctx.invoke(self.bot.get_command("jishaku python"), argument=code)  # type: ignore

        if value := out.getvalue():
            await ctx.send(value)

    @commands.command(aliases=["ee"])
    async def eval2(
        self, ctx: Context, *, code: Annotated[jishaku.codeblocks.Codeblock, jishaku.codeblocks.codeblock_converter]
    ):
        args: dict[str, object] = {
            "ctx": ctx,
            "bot": ctx.bot,
            "client": ctx.bot.cogs["anime"].client,  # type: ignore
            "author": ctx.author,
            "me": ctx.guild.me,
            "channel": ctx.channel,
            "guild": ctx.guild,
            "ref": ctx.message.reference and ctx.message.reference.resolved,
        }

        try:
            async for x in jishaku.repl.AsyncCodeExecutor(code.content, arg_dict=args):
                if x is not None:
                    return await ctx.send(x)
                await ctx.message.add_reaction("\N{WHITE HEAVY CHECK MARK}")

        except Exception as exc:
            await ctx.author.send(f"You fucked up: ```py\n{'\n'.join(format_exception(exc))}\n```")

    @commands.command(aliases=["r"])
    async def reload(self, ctx: Context, extension: Optional[str] = None):
        """Reloads one or more extensions."""
        ext = None
        try:
            if extension is None:
                for ext in list(self.bot.extensions).copy():
                    if ext in ("jishaku",):
                        continue
                    await self.bot.reload_extension(ext)

            else:
                await self.bot.reload_extension(extension)

        except Exception as exc:
            await ctx.message.add_reaction("\N{CROSS MARK}")
            return self.bot.log.error(f"Something went wrong when trying to reload {ext or extension}: ", exc_info=exc)

        await ctx.message.add_reaction("\N{OK HAND SIGN}")

    @commands.command(aliases=["d"])
    async def delete(self, ctx: Context, message_id: Optional[int] = None):
        if message_id is not None:
            try:
                msg = await ctx.fetch_message(message_id)
                await msg.delete()

            except Exception:
                pass

        else:
            async for msg in ctx.history():
                if msg.author == ctx.bot.user:
                    await msg.delete()
                    break

    @commands.command()
    async def sync(self, ctx: Context):
        try:
            synced = await self.bot.tree.sync()
            await ctx.send(f"Synced {len(synced)} commands.")
        except Exception:
            await ctx.message.add_reaction("\N{CROSS MARK}")
            raise

    @staticmethod
    def _resolve(name: str):
        n, *parts = name.split(".")
        module = importlib.import_module(n)

        current_module = f"{n}"
        for part in parts:
            current_module += f".{part}"

            obj = getattr(module, part, None)
            module = importlib.import_module(current_module) if obj is None else obj

        return module

    @commands.command(aliases=["gs"])
    async def getsource(self, ctx: Context, path: str):
        try:
            func = self._resolve(path)

        except ModuleNotFoundError as exc:
            raise GenericError(f"Module not found: `{exc.name}`") from exc

        try:
            source = getsource(func)

        except TypeError as exc:
            raise GenericError(f"Unexpected Type: `{exc.args[0]}`") from exc

        if len(source) > 2000:
            buf = BytesIO(source.encode())

            return await ctx.send(file=discord.File(buf, filename="source.py"))

        await ctx.send(f"```py\n{source}\n```")

    @commands.command()
    async def postservers(self, ctx: Context, site: str) -> None:
        if self.bot.user.id != 741592089342640198:
            raise GenericError("Inapplicable bot ID.")

        match site:
            case "topgg":
                url = "https://top.gg/api/bots/741592089342640198/stats"
                json = {"server_count": len(self.bot.guilds)}
                headers = {"Authorization": TOP_GG or ""}  # for typing

            case "dbl":
                url = "https://discordbotlist.com/api/v1/bots/741592089342640198/stats"
                json = {"guilds": len(self.bot.guilds)}
                headers = {"Authorization": DBL or ""}

            case _:
                raise GenericError("Site not found.")

        async with self.bot.session.post(url, json=json, headers=headers) as resp:
            if not resp.ok:
                raise Exception(await resp.text())

        await ctx.message.add_reaction("\N{WHITE HEAVY CHECK MARK}")

    @commands.command()
    async def insert_anilist_token(self, ctx: Context, user: discord.User = commands.Author):
        """Inserts an AniList tokens into the database for testing purposes."""
        modal = TokenModal()

        button = discord.ui.Button[BaseView](label="Enter Token")

        async def callback(interaction: discord.Interaction[Harmony]):
            await interaction.response.send_modal(modal)

        button.callback = callback

        view = BaseView(ctx.author)
        view.add_item(button)

        url = (
            "https://anilist.co/api/v2/oauth/authorize"
            f"?client_id={ANILIST_ID}"
            "&redirect_uri=https://anilist.co/api/v2/oauth/pin"
            "&response_type=code"
        )

        message = await ctx.send(url, view=view, suppress_embeds=True)
        await modal.wait()

        code = modal.token.value
        oauth = cast("AniList", self.bot.cogs["anime"]).client.oauth

        token = await oauth.get_access_token(code)
        if token is None:
            raise GenericError("Something went wrong when converting the token.")

        crypted = encrypt(token.token)

        query = """
            INSERT INTO anilist_tokens_new (user_id, token, refresh, expiry)
                VALUES ($1, $2, $3, $4)
        """
        try:
            await self.bot.pool.execute(query, user.id, crypted, token.refresh, token.expiry.replace(tzinfo=None))

        except UniqueViolationError:
            raise GenericError("User is already logged in.") from None

        await message.edit(content="Successful.", view=None)

    @commands.command(aliases=["u"])
    async def update(self, ctx: Context):
        proc = await asyncio.create_subprocess_exec(
            *["git", "pull"], stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        out_data, err_data = await proc.communicate()

        result = f"""
            Stdout: ```
                {out_data.decode()}
            ```

            Stderr: ```
                {err_data.decode()}
            ```
        """

        embed = SuccessEmbed(description="Tried pulling, waiting 3 seconds to reload; view pull results:")
        secret_embed = PrimaryEmbed(description=dedent(result))

        view = SecretView(Page(embed=secret_embed), text="results", author=ctx.author)

        view.message = await ctx.send(embed=embed, view=view)
        await asyncio.sleep(3.0)
        await ctx.invoke(self.bot.get_command("reload"))  # type: ignore
