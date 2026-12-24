import discord
from discord.ext import commands

DELETE_LIMIT = 100
DELETE_ERROR_MESSAGE = f"Le nombre de messages à supprimer doit être compris entre 0 et {DELETE_LIMIT}."


class Clean(commands.Cog, description="🛠️ Utilitaires"):
    def __init__(self, bot):
        self.bot = bot

    async def delete_messages(self, ctx, number, user=None):
        if number < 0 or number > DELETE_LIMIT:
            await ctx.send(DELETE_ERROR_MESSAGE)
            return

        if user is not None:
            messages = []
            async for message in ctx.channel.history(limit=DELETE_LIMIT):
                if message.author == user:
                    messages.append(message)
                    if len(messages) == number:
                        break
            await ctx.channel.delete_messages(messages)
            await ctx.send(f"{len(messages)} messages de {user.mention} ont été supprimés.")
        else:
            deleted = await ctx.channel.purge(limit=number)
            await ctx.send(f"{len(deleted)} messages ont été supprimés.")

    @commands.command(name='clean', help='Supprime un certain nombre de messages ou les messages d\'un utilisateur')
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def clean(self, ctx, number: int, user: discord.Member = None):
        await self.delete_messages(ctx, number, user)


async def setup(bot):
    await bot.add_cog(Clean(bot))
    print("Extension Clean chargée avec succès.")
