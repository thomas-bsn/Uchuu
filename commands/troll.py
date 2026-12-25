import asyncio
import os
import random
import discord
from discord.ext import commands

from services.bot_store import BotStore

# Réplique en plus de l'action aléatoire, selon le nom donné à la target
REPLIES = {
    "yazid": "Arrete de flirter avec FEMME {mention}",
    "zoubir": "Alexandre le grand est une grosse pute et GEN G est une equipe de merde, faut vraiment etre timbré mentalement pour idolatrer ces trucs",
    "nabil": "Mon petit cochon d'ARAP, tu veux que je te fasse un petit cadeau ?",
    "leila": "ARRETE DE FLEURTER AVEC FEMBOYS SUBMISSIVES",
}


class Troll(commands.Cog, description="😈 Troll"):
    def __init__(self, bot, store: BotStore):
        self.bot = bot
        self.store = store
        # Gardés en mémoire : on_message passe ici à chaque message
        self.enabled = store.troll_enabled()
        self.targets = store.targets()

    # Partagé par les commandes `troll` et la page /admin

    async def set_enabled(self, enabled: bool) -> None:
        await asyncio.to_thread(self.store.set_troll_enabled, enabled)
        self.enabled = enabled

    async def add_target(self, user, name: str | None = None) -> bool:
        if user.bot:  # le bot se répondrait à lui-même sans fin
            return False
        await asyncio.to_thread(self.store.add_target, user.id, (name or user.name).lower())
        self.targets = await asyncio.to_thread(self.store.targets)
        return True

    async def remove_target(self, user_id: int) -> bool:
        removed = await asyncio.to_thread(self.store.remove_target, user_id)
        self.targets = await asyncio.to_thread(self.store.targets)
        return removed

    async def lgbt(self, message):
        emojis = ["🏳️‍🌈", "🌈", "💜", "❤️‍🔥", "❤️‍🩹", "🌟", "🦄", "🐾", "🎉", "🎊", "🎈", "🎁", "🎶", "🍻", "🍷", "🍔", "🍟", "🍕", "🌺", "🌸", "🌼", "🌻", "🌹"]
        for emoji in emojis:
            await message.add_reaction(emoji)
    
    async def dispense(self, message):
        pass

    @commands.command(name='manyl', help='Envoie une photo au pif')
    async def manyl(self, message):
        folder = 'include/pictures'
        gif_path = os.path.join(folder, random.choice(os.listdir(folder)))
        await message.channel.send(file=discord.File(gif_path))

    async def gif(self, message):
        folder = 'include/pictures'
        gif_path = os.path.join(folder, random.choice(os.listdir(folder)))
        await message.channel.send("PLEURE") 
        await message.channel.send(file=discord.File(gif_path))

    async def insulte_walid(self, message):
        folder = 'include/insultes'
        file_path = os.path.join(folder, random.choice(os.listdir(folder)))

        with open(file_path, 'r', encoding='utf-8') as file:
            content = file.read()

        for chunk in [content[i:i+2000] for i in range(0, len(content), 2000)]:
            await message.channel.send(chunk)

    async def random_function(self, message, name):
        if reply := REPLIES.get(name):
            await message.channel.send(reply.format(mention=f"<@{message.author.id}>"))
        if name == "leila":
            await self.gif(message)

        action = random.choice([self.lgbt, self.gif, self.insulte_walid, self.dispense])
        print(f"{name} : {action.__name__}")
        if action not in (self.lgbt, self.dispense):
            await message.channel.send(f"<@{message.author.id}>")
        await action(message)

    @commands.Cog.listener()
    async def on_message(self, message):
        if not self.enabled or message.content.startswith(self.bot.command_prefix):
            return
        if name := self.targets.get(message.author.id):
            await self.random_function(message, name)

    @commands.group(name='troll', invoke_without_command=True, help='Mode troll : on, off, list, add, remove')
    @commands.is_owner()
    async def troll(self, ctx):
        await self.show(ctx)

    @troll.command(name='on', help='Active le mode troll (reste actif après un redémarrage)')
    @commands.is_owner()
    async def on(self, ctx):
        await self.set_enabled(True)
        await self.show(ctx)

    @troll.command(name='off', help='Désactive le mode troll')
    @commands.is_owner()
    async def off(self, ctx):
        await self.set_enabled(False)
        await self.show(ctx)

    @troll.command(name='list', help="Affiche l'état du mode troll et les targets")
    @commands.is_owner()
    async def show(self, ctx):
        lines = [f"{'😈' if self.enabled else '😇'} **Mode troll {'activé' if self.enabled else 'coupé'}.**"]
        lines += [f'🎯 {name} : <@{user_id}>' for user_id, name in self.targets.items()] or ['Aucune target.']
        await ctx.send("\n".join(lines), allowed_mentions=discord.AllowedMentions.none())

    @troll.command(name='add', help='Ajoute une target', usage='<membre> [nom]',
                   extras={'params': 'membre (requis) : mention ou ID ; nom (optionnel) : pseudo par défaut',
                           'examples': ['troll add @Alice']})
    @commands.is_owner()
    async def add(self, ctx, user: discord.User, name: str = None):
        if not await self.add_target(user, name):
            await ctx.send("❌ Un bot ne peut pas être une target.")
            return
        await self.show(ctx)

    @troll.command(name='remove', help='Retire une target', usage='<membre>')
    @commands.is_owner()
    async def remove(self, ctx, user: discord.User):
        if not await self.remove_target(user.id):
            await ctx.send("🤷 Cette personne n'est pas une target.")
            return
        await self.show(ctx)


async def setup(bot):
    await bot.add_cog(Troll(bot, bot.store))
    print("Extension Troll chargée avec succès.")
