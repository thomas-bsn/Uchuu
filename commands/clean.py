import discord
from discord.ext import commands

DELETE_LIMIT = 100
DELETE_ERROR_MESSAGE = f"❌ Je supprime entre 0 et {DELETE_LIMIT} messages à la fois."


def count(messages) -> str:
    plural = "s" if len(messages) > 1 else ""
    return f"{len(messages)} message{plural} supprimé{plural}"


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
            await ctx.send(f"🧹 {count(messages)} de {user.mention}.")
        else:
            deleted = await ctx.channel.purge(limit=number)
            await ctx.send(f"🧹 {count(deleted)}.")

    @commands.command(name='clean', help="Supprime les derniers messages du salon, ou ceux d'une seule personne",
                      usage='<nombre> [membre]', extras={'examples': ['clean 20', 'clean 20 @Hugo']})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def clean(self, ctx, number: int, user: discord.Member = None):
        await self.delete_messages(ctx, number, user)


async def setup(bot):
    await bot.add_cog(Clean(bot))
    print("Extension Clean chargée avec succès.")
