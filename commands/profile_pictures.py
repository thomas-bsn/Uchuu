import asyncio
import io
import logging
import zipfile

import discord
from discord.ext import commands

log = logging.getLogger(__name__)

# Marge sous la limite d'upload du serveur (en-têtes multipart, etc.).
UPLOAD_MARGIN = 256 * 1024
MAX_CONCURRENT_DOWNLOADS = 8


def sanitize(name):
    return "".join(c if c.isalnum() else "_" for c in name) or "membre"


def unique_filenames(entries):
    """entries: [(nom, extension, données)] -> [(nom_de_fichier_unique, données)]."""
    seen = {}
    result = []
    for name, ext, data in entries:
        base = sanitize(name)
        count = seen.get(base, 0)
        seen[base] = count + 1
        filename = f"{base}.{ext}" if count == 0 else f"{base}_{count + 1}.{ext}"
        result.append((filename, data))
    return result


def build_zips(files, max_size):
    """Range les fichiers dans une ou plusieurs archives de moins de max_size octets."""
    archives = []
    current, current_size = [], 0
    for filename, data in files:
        entry_size = len(data) + len(filename) * 2 + 100  # données + en-têtes zip
        if current and current_size + entry_size > max_size:
            archives.append(current)
            current, current_size = [], 0
        current.append((filename, data))
        current_size += entry_size
    if current:
        archives.append(current)

    buffers = []
    for archive in archives:
        buffer = io.BytesIO()
        # Les images sont déjà compressées : ZIP_STORED évite du CPU inutile sur le NAS.
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as zf:
            for filename, data in archive:
                zf.writestr(filename, data)
        buffer.seek(0)
        buffers.append(buffer)
    return buffers


class ProfilePictures(commands.Cog, description="🛠️ Utilitaires"):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name='pp', aliases=['download_pp'], help='Envoie un .zip avec les PP de tous les membres du serveur')
    @commands.guild_only()
    @commands.is_owner()
    async def download_pp(self, ctx):
        members = [m for m in ctx.guild.members if not m.bot and m.avatar]
        loading = await ctx.send(f"⏳ Je récupère {len(members)} photos de profil.")

        semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)

        async def fetch(member):
            asset = member.avatar
            ext = "gif" if asset.is_animated() else "png"
            asset = asset.with_static_format("png")
            async with semaphore:
                try:
                    return member.name, ext, await asset.read()
                except discord.HTTPException as exc:
                    log.warning("PP de %s non récupérée : %s", member.name, exc)
                    return None

        results = await asyncio.gather(*(fetch(m) for m in members))
        files = unique_filenames([r for r in results if r is not None])

        if not files:
            await loading.edit(content="🤷 Aucune photo de profil à récupérer.")
            return

        max_size = ctx.guild.filesize_limit - UPLOAD_MARGIN
        zips = await asyncio.to_thread(build_zips, files, max_size)

        await loading.edit(content=f"✅ {len(files)} photos de profil récupérées.")
        for index, buffer in enumerate(zips, start=1):
            filename = "pp_membres.zip" if len(zips) == 1 else f"pp_membres_{index}.zip"
            await ctx.send(file=discord.File(buffer, filename))


async def setup(bot):
    await bot.add_cog(ProfilePictures(bot))
