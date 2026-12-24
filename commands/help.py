from discord.ext import commands

MAX_MESSAGE = 1900  # Discord limite un message à 2000 caractères


def split_message(text: str) -> list[str]:
    chunks, current = [], ""
    for line in text.split("\n"):
        if current and len(current) + len(line) + 1 > MAX_MESSAGE:
            chunks.append(current)
            current = ""
        current += ("\n" if current else "") + line
    return chunks + [current] if current else chunks


def signature(command) -> str:
    """Signature affichée ; pour un groupe : ses sous-commandes."""
    if isinstance(command, commands.Group) and command.commands:
        return "<" + "|".join(sub.name for sub in command.commands) + ">"
    return command.signature


def detail(command, prefix: str) -> str:
    lines = [
        f"Aide pour la commande `{command.qualified_name}` :",
        f"Description : {command.help}",
        f"Utilisation : `{prefix}{command.qualified_name} {signature(command)}`",
    ]
    if params := command.extras.get("params"):
        lines.append(f"Paramètres : {params}")
    if permission := command.extras.get("permission"):
        lines.append(f"Permission : {permission}")
    lines += [f"Exemple : `{prefix}{example}`" for example in command.extras.get("examples", [])]
    return "\n".join(lines)


class Help(commands.Cog, description="🛠️ Utilitaires"):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name='help', aliases=['helps'], help='Affiche les commandes que tu peux utiliser', usage='[commande]')
    async def help_command(self, ctx, *args):
        prefix = self.bot.command_prefix
        if not args:
            response = await self.overview(ctx, prefix)
        else:
            # Aide d'une commande (et de ses sous-commandes pour un groupe)
            name = " ".join(args)
            command = self.bot.get_command(name)
            if command is None:
                await ctx.send(f"La commande `{name}` n'existe pas.")
                return
            blocks = [detail(command, prefix)]
            if isinstance(command, commands.Group):
                blocks += [detail(sub, prefix) for sub in command.commands]
            response = "\n\n".join(blocks)
        for chunk in split_message(response):
            await ctx.send(chunk)

    async def overview(self, ctx, prefix: str) -> str:
        """Commandes utilisables par l'auteur, rangées par catégorie (= description du cog)."""
        categories: dict[str, list[str]] = {}
        for command in sorted(self.bot.commands, key=lambda c: c.name):
            if command.hidden:
                continue
            try:
                if not await command.can_run(ctx):
                    continue
            except commands.CommandError:
                continue
            title = (command.cog and command.cog.description) or "Autres"
            categories.setdefault(title, []).append(f"`{prefix}{command.name}` : {command.help}")
        blocks = [f"**{title}**\n" + "\n".join(lines) for title, lines in sorted(categories.items())]
        return "\n\n".join([*blocks, f"Détails : `{prefix}help <commande>`"])


async def setup(bot):
    bot.help_command = None  # remplace le `help` intégré de discord.py
    await bot.add_cog(Help(bot))
    print("Extension Help chargée avec succès.")
