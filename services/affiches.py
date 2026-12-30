"""Affiches des messages Discord, dessinées avec Pillow : PNG fixes et GIF en boucle.

Chaque fonction publique renvoie `(octets, extension)`. Toujours passer par `affiche()` : le dessin se fait
hors de la boucle du bot, et un dessin raté ou trop long renvoie None (l'appelant envoie son texte).
Chaque image d'un GIF contient tout le texte : Discord peut n'en montrer qu'une.
"""
from __future__ import annotations

import asyncio
import io
import logging
import math
import random
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any

import discord
import requests
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from services.shameless_payloads import TEAM_KEYS, players_of, teams_of

logger = logging.getLogger(__name__)

DRAW_TIMEOUT_SECONDS = 10.0
ASSETS = Path(__file__).resolve().parent.parent / "include" / "affiches"
CHAMPIONS = Path(tempfile.gettempdir()) / "uchuu-champions"
CHAMPION_URL = "https://ddragon.leagueoflegends.com/cdn/img/champion/{kind}/{champion}_0.jpg"

BLUE, RED, GOLD, BROWN, GREEN = (76, 154, 255), (255, 90, 79), (242, 193, 78), (192, 138, 82), (62, 207, 142)
BLACK, WHITE = (8, 8, 10), (255, 255, 255)
TEAM_COLORS = {"A": BLUE, "B": RED}
W, H = 640, 400  # GIF

Drawing = tuple[bytes, str]


async def affiche(draw, *args, alt: str) -> discord.File | None:
    """Le fichier à joindre, ou None si le dessin échoue."""
    try:
        content, extension = await asyncio.wait_for(asyncio.to_thread(draw, *args), DRAW_TIMEOUT_SECONDS)
    except Exception:  # une affiche ratée ne doit jamais empêcher un message de partir
        logger.warning("affiche %s non dessinée, message envoyé en texte", draw.__name__, exc_info=True)
        return None
    return discord.File(io.BytesIO(content), f"{draw.__name__}.{extension}", description=alt[:1024])


async def carte(kind: str, title: str, subtitle: str, text: str, view: discord.ui.View | None = None) -> dict[str, Any]:
    """Un message complet : le bandeau, puis le texte dans un cadre de la même couleur."""
    file = await affiche(bandeau, kind, title, subtitle, alt=f"{title}. {subtitle}")
    embed = discord.Embed(title=None if file else f"{title} · {subtitle}", description=text, colour=discord.Colour.from_rgb(*BANNERS[kind][0]))
    return {"embed": embed, **({"file": file} if file else {}), **({"view": view} if view else {})}


def lien(label: str, emoji: str, url: str | None) -> discord.ui.View | None:
    """Un bouton qui ouvre une page, s'il y a une page."""
    if not url:
        return None
    return discord.ui.View(timeout=None).add_item(discord.ui.Button(label=label, emoji=emoji, url=url))


# =========================
# OUTILS
# =========================

@lru_cache(maxsize=256)
def _font(size: int, name: str = "sofia", weight: int = 900):
    font = ImageFont.truetype(str(ASSETS / f"{name}.ttf"), size)
    font.set_variation_by_axes([weight])
    return font


def _small(size: int):
    return _font(size, "geist", 600)


def _fit(text: str, size: int, width: float, name: str = "sofia", weight: int = 900):
    """La plus grande police qui fait tenir le texte dans la largeur."""
    while size > 16 and _font(size, name, weight).getlength(text) > width:
        size -= 2
    return _font(size, name, weight)


def lisible(text: str) -> str:
    """Le texte sans les caractères que la police n'a pas (emojis, lettres décorées des pseudos)."""
    missing = bytes(_font(40).getmask("\U0010FFFF"))
    kept = "".join(c for c in text if c.isspace() or bytes(_font(40).getmask(c)) not in (missing, b""))
    if not kept.strip():
        raise ValueError("aucun caractère dessinable")
    return " ".join(kept.split())


def _text(im: Image.Image, xy, text: str, font, color=WHITE, anchor="ls", glow=None, radius=14, shadow=True) -> None:
    """Écrit sur une image RGB, ou sur un calque RGBA transparent."""
    if shadow or glow:
        mask = Image.new("L", im.size)
        ImageDraw.Draw(mask).text(xy, text, font=font, fill=255, anchor=anchor)
        layers = []
        if shadow:
            soft = ImageChops.offset(mask, 0, max(2, font.size // 28)).filter(ImageFilter.GaussianBlur(max(2, font.size // 22)))
            layers.append(((0, 0, 0), soft))
        if glow:
            layers.append((glow, mask.filter(ImageFilter.GaussianBlur(radius)).point(lambda v: int(v * .75))))
        for tone, alpha in layers:
            if im.mode == "RGBA":
                layer = Image.new("RGBA", im.size, tone)
                layer.putalpha(alpha)
                im.alpha_composite(layer)
            else:
                im.paste(tone, (0, 0), alpha)
    ImageDraw.Draw(im).text(xy, text, font=font, fill=color, anchor=anchor)


def _cover(im: Image.Image, width: int, height: int, x=.5, y=.3) -> Image.Image:
    return ImageOps.fit(im, (width, height), Image.LANCZOS, centering=(x, y))


def _ramp(width: int, height: int, points, vertical=True) -> Image.Image:
    """Masque en dégradé ; `points` : [(position 0..1, opacité 0..255)]."""
    length = height if vertical else width
    values = []
    for i in range(length):
        at = i / max(1, length - 1)
        right = next((k for k, (p, _) in enumerate(points) if p >= at), len(points) - 1)
        (p0, o0), (p1, o1) = points[max(0, right - 1)], points[right]
        values.append(int(o1 if p1 == p0 or at > p1 else o0 + (o1 - o0) * max(0, at - p0) / (p1 - p0)))
    line = Image.frombytes("L", (1, length) if vertical else (length, 1), bytes(values))
    return line.resize((width, height))


def _blend(width: int, height: int, first, second, vertical=True) -> Image.Image:
    size = (width, height)
    return Image.composite(Image.new("RGB", size, second), Image.new("RGB", size, first), _ramp(width, height, [(0, 0), (1, 255)], vertical))


def _tint(im: Image.Image, color, amount=.6) -> Image.Image:
    return Image.blend(im, ImageOps.colorize(ImageOps.grayscale(im), (6, 6, 9), WHITE, mid=color), amount)


def _polygon(size, points) -> Image.Image:
    mask = Image.new("L", (size[0] * 3, size[1] * 3))
    ImageDraw.Draw(mask).polygon([(x * 3, y * 3) for x, y in points], fill=255)
    return mask.resize(size, Image.LANCZOS)


@lru_cache(maxsize=512)
def _emoji(name: str, size: int, turn: int = 0) -> Image.Image:
    im = Image.open(ASSETS / f"{name}.png").convert("RGBA").resize((size, size), Image.LANCZOS)
    return im.rotate(turn, Image.BICUBIC, expand=True) if turn else im


def _stick(im: Image.Image, sprite: Image.Image, x: float, y: float, shadow=True, opacity=1.) -> None:
    """Colle le sprite, centré sur (x, y)."""
    alpha = sprite.getchannel("A")
    if opacity < 1:
        alpha = alpha.point(lambda v: int(v * opacity))
    left, top = int(x - sprite.width / 2), int(y - sprite.height / 2)
    if shadow:
        soft = alpha.filter(ImageFilter.GaussianBlur(max(2, sprite.width // 16))).point(lambda v: int(v * .55))
        im.paste((0, 0, 0), (left, top + max(2, sprite.width // 18)), soft)
    im.paste(sprite.convert("RGB"), (left, top), alpha)


def _halo(im: Image.Image, x: float, y: float, radius: int, color, strength=.6) -> None:
    disc = Image.radial_gradient("L").resize((2 * radius, 2 * radius)).point(lambda v: int(max(0, 255 - v * 1.42) * strength))
    mask = Image.new("L", im.size)
    mask.paste(disc, (int(x - radius), int(y - radius)))
    light = Image.composite(Image.new("RGB", im.size, color), Image.new("RGB", im.size), mask)
    im.paste(ImageChops.screen(im, light))


def _stripes(im: Image.Image, step: int, width: int, slant: int, opacity: int) -> None:
    mask = Image.new("L", im.size)
    draw = ImageDraw.Draw(mask)
    for x in range(-2 * step, im.width + step, step):
        draw.polygon([(x + slant, 0), (x + slant + width, 0), (x + width, im.height), (x, im.height)], fill=opacity)
    im.paste(WHITE, (0, 0), mask)


def _score(im: Image.Image, x: float, y: int, score: dict[str, Any], size: int, dash=(170, 170, 180)) -> float:
    """« 1 – 0 » aux couleurs des équipes ; renvoie l'abscisse de fin."""
    font = _font(size)
    for text, color in ((f"{score['A']:g}", BLUE), ("–", dash), (f"{score['B']:g}", RED)):
        _text(im, (x, y), text, font, color)
        x += font.getlength(text) + size * .14
    return x


def _png(im: Image.Image) -> Drawing:
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    return out.getvalue(), "png"


_BAYER = Image.frombytes("L", (4, 4), bytes(int(v / 16 * 13) for v in (0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)))


def _gif(frames: list[Image.Image], ms: int, tones: Image.Image | None = None) -> Drawing:
    """Palette commune et trame fixe : les zones immobiles ne scintillent pas et le fichier reste léger.

    `tones` : une image dont les couleurs doivent rester fidèles, même si elle occupe peu de place."""
    width, height = frames[0].size
    pattern = Image.new("L", (width, height))
    for y in range(0, height, 4):
        for x in range(0, width, 4):
            pattern.paste(_BAYER, (x, y))
    pattern = Image.merge("RGB", (pattern,) * 3)
    sample = Image.new("RGB", (width, height * 3 + (tones.height if tones else 0)))
    for i in range(3):
        sample.paste(frames[i * len(frames) // 3], (0, height * i))
    if tones:
        sample.paste(tones, (0, height * 3))
    palette = sample.quantize(255, Image.Quantize.MEDIANCUT)

    def index(frame: Image.Image) -> Image.Image:
        r, g, b = frame.split()
        white = ImageChops.darker(ImageChops.darker(r, g), b).point(lambda v: 255 if v > 238 else 0)
        dithered = ImageChops.add(frame, pattern, 1, -6)
        dithered.paste(frame, (0, 0), white)  # le blanc du texte reste uni
        return dithered.quantize(palette=palette, dither=Image.Dither.NONE)

    first, *rest = [index(frame) for frame in frames]
    out = io.BytesIO()
    first.save(out, "GIF", save_all=True, append_images=rest, duration=ms, loop=0, optimize=False, disposal=1)
    return out.getvalue(), "gif"


def _champion(champion: Any, kind: str = "centered") -> Image.Image:
    """Portrait d'un champion (`centered` ou `splash`), gardé sur le disque ; un fond uni s'il est introuvable."""
    plain = Image.new("RGB", (1280, 720), (34, 36, 48))
    if not isinstance(champion, str) or not re.fullmatch(r"[A-Za-z0-9]{1,40}", champion):
        return plain
    if champion == "Fiddlesticks":  # Riot nomme ses fichiers autrement
        champion = "FiddleSticks"
    path = CHAMPIONS / f"{kind}-{champion}.jpg"
    try:
        if not path.exists():
            response = requests.get(CHAMPION_URL.format(kind=kind, champion=champion), timeout=4)
            response.raise_for_status()
            Image.open(io.BytesIO(response.content)).verify()
            CHAMPIONS.mkdir(parents=True, exist_ok=True)
            path.write_bytes(response.content)
        return Image.open(path).convert("RGB")
    except (requests.RequestException, OSError) as error:
        logger.warning("affiche : portrait de %s indisponible (%s)", champion, type(error).__name__)
        return plain


# =========================
# SHAMELESS
# =========================

def _number(value: Any) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _name(player: dict[str, Any]) -> str:
    return lisible(str(player.get("name") or "?"))


def _team_name(teams: dict, key: str) -> str:
    return lisible(str(teams[key].get("name") or f"Équipe {key}"))


def _valid_score(data: dict[str, Any]) -> dict[str, float] | None:
    score = data.get("series_score")
    if not isinstance(score, dict) or any(_number(score.get(key)) is None for key in TEAM_KEYS):
        return None
    return score


def serie_est_gagnee(data: dict[str, Any]) -> bool:
    """La dernière Game vient de donner la Série au vainqueur (un BO1 n'a que son récap)."""
    score, best_of, winner = _valid_score(data), _number(data.get("best_of")), data.get("winner")
    return bool(score and best_of and best_of > 1 and winner in TEAM_KEYS and score[winner] > best_of / 2)


def meilleur(players: list[dict[str, Any]]) -> dict[str, Any] | None:
    rated = [p for p in players if _number(p.get("performance_score")) is not None]
    return max(rated, key=lambda p: p["performance_score"], default=None)


# Duels montrés quand la draft n'est pas connue : (équipe A, équipe B), avec le cadrage horizontal de chaque splash
RIVALS = (
    (("Yasuo", .98), ("Yone", .5)),
    (("Garen", .84), ("Darius", .62)),
    (("Vi", .55), ("Jinx", .5)),
    (("Lucian", .78), ("Thresh", .5)),
)
SERIES_W, SLANT = 800, 46


def _rivals(data: dict[str, Any]):
    """Le même duel pendant toute la Série, un autre à la suivante."""
    return RIVALS[random.Random(str(data.get("series_id") or data.get("game_id"))).randrange(len(RIVALS))]


def _portraits(champions: list[Any], kinds: list[str] | None = None) -> list[Image.Image]:
    with ThreadPoolExecutor(8) as pool:  # dix portraits à télécharger la première fois
        return list(pool.map(_champion, champions, kinds or ["centered"] * len(champions)))


def _blade(im: Image.Image, art: Image.Image, x: float, width: float, height: int, slant: int = SLANT, x_focus=.5) -> None:
    """Une lame penchée, assombrie en bas pour le texte."""
    tile = ImageEnhance.Color(_cover(art, int(width + slant + 10), height, x_focus, .08)).enhance(1.2)
    tile.paste(BLACK, (0, 0), _ramp(tile.width, height, [(0, 0), (.5, 0), (.82, 215), (1, 245)]))
    layer = Image.new("RGB", im.size)
    layer.paste(tile, (int(x), 0))
    im.paste(layer, (0, 0), _polygon(im.size, [(x + slant, 0), (x + width + slant - 6, 0), (x + width - 6, height), (x, height)]))


def _tag(im: Image.Image, x: float, y: float, text: str, size: int, color, ink) -> None:
    """Une étiquette penchée, centrée sur (x, y)."""
    half, tall = _font(size).getlength(text) / 2 + 16, size * .62
    im.paste(color, (0, 0), _polygon(im.size, [(x - half + 6, y - tall), (x + half + 6, y - tall), (x + half - 6, y + tall), (x - half - 6, y + tall)]))
    ImageDraw.Draw(im).text((x, y), text, font=_font(size), fill=ink, anchor="mm")


def _bolt(draw: ImageDraw.ImageDraw, points, rng: random.Random, spread: float, strokes) -> None:
    path = []
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        path += [(x1 + (x2 - x1) * k / 9 + rng.uniform(-spread, spread), y1 + (y2 - y1) * k / 9) for k in range(9)]
    for color, width in strokes:
        draw.line([*path, points[-1]], fill=color, width=width, joint="curve")


def _picks(team: dict[str, Any]) -> list[str]:
    picks = team.get("picks")
    return [p for p in picks if isinstance(p, str)] if isinstance(picks, list) else []


def annonce(data: dict[str, Any]) -> Drawing:
    """Début de Série : les champions de la draft face à face (sans dire qui joue quoi), sinon deux rivaux."""
    teams = teams_of(data)
    rosters = [players_of(teams.get(key, {})) for key in TEAM_KEYS]
    if not all(rosters):
        raise ValueError("annonce sans joueurs")
    width, art_h, height = SERIES_W, 350, 450
    picks = [_picks(teams[key]) for key in TEAM_KEYS]
    im = Image.new("RGB", (width, height), BLACK)
    if all(len(side) == 5 for side in picks):
        arts = _portraits(picks[0] + picks[1])
        step = (width + SLANT) / 10
        for i, art in enumerate(arts):
            _blade(im, _tint(art, BLUE if i < 5 else RED, .22), i * step - SLANT, step, art_h)
    else:
        duel = _rivals(data)
        arts = _portraits([name for name, _ in duel], ["splash"] * 2)
        for i, (art, (_, focus)) in enumerate(zip(arts, duel)):
            _blade(im, _tint(art, BLUE if i == 0 else RED, .38), -SLANT if i == 0 else width / 2 - SLANT / 2, width / 2 + SLANT / 2, art_h, x_focus=focus)
    for key, roster, x, anchor in (("A", rosters[0], 28, "ls"), ("B", rosters[1], width - 28, "rs")):
        name = _team_name(teams, key)
        _text(im, (x, 382), name, _fit(name, 54, 300), TEAM_COLORS[key], anchor)
        names = "  ".join(_name(p) for p in roster)
        _text(im, (x, 424), names, _fit(names, 34, width / 2 - 44), anchor=anchor)

    best_of, number = _number(data.get("best_of")), data.get("game_number") or 1
    top, bottom = (width / 2 + SLANT / 2, -5), (width / 2 - SLANT / 2, art_h)
    frames = []
    for i in range(16):
        rng = random.Random(i)
        light = Image.new("RGB", im.size)
        draw = ImageDraw.Draw(light)
        _bolt(draw, [top, (width / 2, art_h / 2), bottom], rng, 9, (((90, 120, 255), 16), ((190, 210, 255), 8), (WHITE, 4)))
        if i % 3 == 0:  # une étincelle qui part sur le côté
            y, way = rng.randint(40, art_h - 60), rng.choice((-1, 1))
            _bolt(draw, [(width / 2, y), (width / 2 + way * rng.randint(60, 130), y + rng.randint(-50, 50))], rng, 10, (((90, 120, 255), 7), (WHITE, 2)))
        frame = ImageChops.screen(ImageChops.screen(im, light.filter(ImageFilter.GaussianBlur(11))), light)
        flash = {0: .28, 1: .12}.get(i, 0)
        if flash:
            frame = Image.blend(frame, Image.new("RGB", im.size, (220, 230, 255)), flash)
        _text(frame, (width / 2, 190), "VS", _font({0: 176, 1: 168}.get(i, 160)), anchor="mm", glow=(80, 110, 255))
        _tag(frame, width / 2, 306, f"BO{best_of:g}, game {number}" if best_of else f"Game {number}", 28, WHITE, BLACK)
        frames.append(frame)
    return _gif(frames, 90)


def _team_art(im: Image.Image, data: dict[str, Any], winner: str, height: int, best) -> float | None:
    """Les gagnants en lames, le meilleur au milieu et en grand ; un seul rival si leurs champions sont inconnus. Rend l'abscisse du meilleur."""
    players = players_of(teams_of(data)[winner])
    if not 1 <= len(players) <= 5 or not all(isinstance(p.get("champion"), str) for p in players):
        name, focus = _rivals(data)[TEAM_KEYS.index(winner)]
        art = _tint(_cover(_champion(name, "splash"), im.width, height, focus, .1), TEAM_COLORS[winner], .35)
        art.paste(BLACK, (0, 0), _ramp(im.width, height, [(0, 0), (.4, 20), (1, 235)]))
        im.paste(art, (0, 0))
        step = im.width / len(players)
        for i, player in enumerate(players):
            _text(im, (step * (i + .5), height - 30), _name(player), _fit(_name(player), 46, step - 20), anchor="ms")
        return None

    if best in players:
        others = [p for p in players if p is not best]
        players = [*others[:len(others) // 2], best, *others[len(others) // 2:]]
    share = (im.width + SLANT - 10) / (len(players) + (.8 if best in players else 0))
    arts = _portraits([p["champion"] for p in players], ["splash" if p is best else "centered" for p in players])
    x, spot = -18., None
    for player, art in zip(players, arts):
        star = player is best
        size = share * 1.8 if star else share
        _blade(im, art, x, size, height)
        middle = min(x + size / 2 + 6, im.width - 8 - size * .42)  # la dernière lame sort un peu de l'image
        kda = [_number(player.get(k)) for k in ("kills", "deaths", "assists")]
        _text(im, (middle, height - 40), _name(player), _fit(_name(player), 64 if star else 36, size * .84), anchor="ms")
        if None not in kda:
            _text(im, (middle, height - 10), "/".join(f"{v:g}" for v in kda), _font(32 if star else 26, weight=800), (228, 228, 235), "ms")
        if star:
            spot = middle
        x += size
    return spot


def _sweep(im: Image.Image, area: Image.Image, t: float) -> None:
    """Un reflet qui traverse la zone."""
    x = (t * 1.6 - .3) * im.width
    ray = Image.new("L", im.size)
    ImageDraw.Draw(ray).polygon([(x, 0), (x + 70, 0), (x - 30, im.height), (x - 100, im.height)], fill=150)
    im.paste(WHITE, (0, 0), ImageChops.multiply(area, ray.filter(ImageFilter.GaussianBlur(12))))


def recap(data: dict[str, Any]) -> Drawing:
    """Fin de Game : les gagnants en lames, le bandeau du vainqueur et du score, puis les battus sur une ligne."""
    teams, winner = teams_of(data), data.get("winner")
    rosters = {key: players_of(team) for key, team in teams.items()}
    if winner not in TEAM_KEYS or not all(rosters.get(key) for key in TEAM_KEYS):
        raise ValueError("game sans vainqueur ou sans joueurs")
    loser, color = "B" if winner == "A" else "A", TEAM_COLORS[winner]
    best = meilleur(rosters["A"] + rosters["B"])
    top, bottom = 400, 492
    im = Image.new("RGB", (SERIES_W, 560), BLACK)
    spot = _team_art(im, data, winner, top, best)

    edge = [(0, top), (560, top), (536, bottom), (0, bottom)]
    band = _polygon(im.size, edge)
    im.paste(color, (0, 0), band)
    title = f"Victoire {_team_name(teams, winner)}"
    _text(im, (26, 468), title, _fit(title, 78, 490), shadow=False)
    if score := _valid_score(data):
        _score(im, 580, 468, score, 72)
    number, best_of, duration = data.get("game_number"), _number(data.get("best_of")), _number(data.get("duration_seconds"))
    facts = [f"Game {number}" if number else "", f"en BO{best_of:g}" if best_of else "",
             f"{int(duration) // 60}:{int(duration) % 60:02d}" if duration is not None else ""]
    for i, fact in enumerate(filter(None, facts)):
        _text(im, (SERIES_W - 24, 428 + i * 24), fact, _small(17), (214, 214, 224), "rs", shadow=False)

    name = _team_name(teams, loser)
    font = _fit(name, 34, 200)
    _text(im, (26, 538), name, font, TEAM_COLORS[loser], shadow=False)
    lines = []
    for player in rosters[loser]:
        kda = [_number(player.get(k)) for k in ("kills", "deaths", "assists")]
        lines.append(_name(player) + ("" if None in kda else " " + "/".join(f"{v:g}" for v in kda)) + (" (MVP)" if player is best else ""))
    left, text = 46 + font.getlength(name), "   ".join(lines)
    _text(im, (left, 536), text, _fit(text, 26, SERIES_W - 24 - left, weight=800), (196, 196, 206), shadow=False)

    frames = []
    for i in range(16):
        frame = im.copy()
        _sweep(frame, band, i / 16)
        if spot is not None:
            _halo(frame, spot, top - 112, 150, (255, 200, 80), .3 + .2 * math.sin(2 * math.pi * i / 16))
            _tag(frame, spot, top - 112, "MVP", 34, GOLD, BLACK)
        frames.append(frame)
    return _gif(frames, 80)


def grosse_merde(name: str, subtitle: str, champion: str | None) -> Drawing:
    """Résultat du vote : pluie de crottes sur le champion joué par l'élu."""
    base = ImageEnhance.Contrast(_cover(_champion(champion, "splash"), W, H, .55, .1)).enhance(1.25)
    base = ImageOps.colorize(ImageOps.grayscale(base), (22, 11, 4), (255, 214, 150), mid=(134, 84, 40))
    base.paste((38, 19, 7), (0, 0), _ramp(W, H, [(0, 235), (.42, 170), (.75, 0)], vertical=False))
    base.paste((20, 10, 3), (0, 0), _ramp(W, H, [(0, 0), (.45, 0), (1, 225)]))
    _halo(base, 500, 210, 170, (255, 190, 90), .35)
    words = Image.new("RGBA", (W, H))
    _text(words, (28, 150), "LA GROSSE MERDE", _font(66), (255, 200, 120))
    name = lisible(name)
    _text(words, (34, 290), name, _fit(name, 178, 350), glow=(255, 150, 50), radius=16)
    _text(words, (32, 366), subtitle, _small(23), (255, 232, 205))

    rng = random.Random(8)
    rain = [(rng.uniform(.56, .99), rng.random(), rng.choice((1, 1, 2)), rng.choice((26, 34, 46, 58)), rng.uniform(0, 360), rng.choice((-1, 1)))
            for _ in range(16)]

    def drop(im, t, front):
        for x, y, speed, size, angle, way in rain:
            if (size >= 46) == front:
                sprite = _emoji("caca", size, round((angle + way * 360 * t) / 12) * 12 % 360)
                _stick(im, sprite, x * W, ((y + speed * t) % 1) * (H + 100) - 50, front, 1 if front else .8)

    frames = []
    for i in range(24):
        t = i / 24
        im = base.copy()
        drop(im, t, front=False)
        jump, size = abs(math.sin(2 * math.pi * t)), 172
        king = _emoji("caca", size).resize((int(size * (1.1 - .1 * jump)), int(size * (.9 + .12 * jump))), Image.LANCZOS)
        sink = size - king.height
        _stick(im, king, 500, 232 - 52 * jump + sink / 2)
        _stick(im, _emoji("couronne", 92, -12), 512, 150 - 62 * jump + sink * .8, shadow=False)
        for k in range(3):
            a = 2 * math.pi * (t * (1 if k % 2 else -1) + k / 3)
            fly = _emoji("mouche", 30, int(math.degrees(-a) // 15 * 15 % 360))
            _stick(im, fly, 500 + 126 * math.cos(a), 175 + 58 * math.sin(2 * a if k == 2 else a), shadow=False)
        drop(im, t, front=True)
        im.paste(words, (0, 0), words)
        frames.append(im)
    return _gif(frames, 85)


def serie_gagnee(data: dict[str, Any]) -> Drawing:
    """La Série est finie : les gagnants en lames, la coupe et les confettis."""
    teams, winner = teams_of(data), data["winner"]
    top = 340
    im = Image.new("RGB", (SERIES_W, 450), BLACK)
    _team_art(im, data, winner, top, meilleur(players_of(teams[winner])))
    ImageDraw.Draw(im).rectangle((0, top, SERIES_W, 450), fill=GOLD)
    band = Image.new("L", im.size)
    ImageDraw.Draw(band).rectangle((0, top, SERIES_W, 450), fill=255)
    team, score = _team_name(teams, winner), _valid_score(data)
    title = f"{team} gagne la Série"
    _text(im, (138, 418), title, _fit(title, 78, 460), BLACK, shadow=False)
    _text(im, (SERIES_W - 30, 424), f"{score['A']:g} – {score['B']:g}", _font(98), BLACK, "rs", shadow=False)

    rng = random.Random(4)
    tones = [BLUE, RED, GOLD, WHITE, GREEN, (255, 140, 210)]
    confetti = [(rng.random(), rng.random(), rng.choice((1, 1, 2)), rng.choice(tones), rng.uniform(5, 10), rng.random(), rng.choice((1, 2, 3)))
                for _ in range(56)]
    frames = []
    for i in range(20):
        t = i / 20
        fall = im.copy()
        draw = ImageDraw.Draw(fall)
        for x, y, speed, tone, size, phase, turns in confetti:
            cx, cy = x * SERIES_W + 14 * math.sin(2 * math.pi * (t + phase)), ((y + speed * t) % 1) * (top + 30) - 15
            a = 2 * math.pi * (turns * t + phase)
            w, h, sin, cos = size * abs(math.cos(a)) + 1.5, size * .62, math.sin(a / turns), math.cos(a / turns)
            draw.polygon([(cx + u * cos - v * sin, cy + u * sin + v * cos) for u, v in ((-w, -h), (w, -h), (w, h), (-w, h))],
                         fill=tuple(int(c * (.7 + .3 * abs(math.cos(a)))) for c in tone))
        fall.paste(im.crop((0, top, SERIES_W, 450)), (0, top))
        _sweep(fall, band, t)
        _stick(fall, _emoji("coupe", 124), 72, 388 - 5 * math.sin(2 * math.pi * t))
        frames.append(fall)
    return _gif(frames, 80)


# Couleur de chaque tier de cost, du plus bas au plus haut
TIERS = {"D": (176, 108, 74), "C": (140, 172, 188), "B": BLUE, "A": GREEN, "S": GOLD, "SS": RED}
RANK_W, RANK_H, COIN_Y = 720, 540, 288


def _dark(color, amount: float) -> tuple[int, ...]:
    return tuple(int(v * amount) for v in color)


@lru_cache(maxsize=64)
def _coin(tier: str, size: int, turn: int = 0) -> Image.Image:
    """La pièce du tier, avec une marge transparente pour son ombre."""
    coin = Image.open(ASSETS / f"cost-{tier.lower()}.webp").convert("RGBA").resize((size, size), Image.LANCZOS)
    if turn:
        coin = coin.rotate(turn, Image.BICUBIC, expand=True)
    return ImageOps.expand(coin, size // 6, (0, 0, 0, 0))


def _cracked(coin: Image.Image) -> Image.Image:
    """La même pièce, fendue par trois fissures."""
    width, height = coin.size
    cracks = Image.new("L", coin.size)
    draw, rng = ImageDraw.Draw(cracks), random.Random(3)
    for start in (-1.9, .2, 1.5):
        x, y = width * .52, height * .42
        for _ in range(7):
            angle = start + rng.uniform(-.6, .6)
            end = x + width * .085 * math.cos(angle), y + height * .085 * math.sin(angle)
            draw.line((x, y, *end), fill=255, width=max(3, width // 55))
            x, y = end
    coin = coin.copy()
    coin.paste((8, 8, 14), (0, 0), ImageChops.multiply(cracks, coin.getchannel("A")))
    return coin


def _diamond(draw: ImageDraw.ImageDraw, x: float, y: float, r: int, color) -> None:
    draw.polygon([(x - r, y), (x, y - r), (x + r, y), (x, y + r)], fill=color)


def _rays(color, turn: float) -> Image.Image:
    """Des rayons derrière la pièce, à ajouter en lumière."""
    mask = Image.new("L", (RANK_W // 2, RANK_H // 2))
    draw, (cx, cy) = ImageDraw.Draw(mask), (RANK_W / 4, COIN_Y / 2)
    for k in range(14):
        angle, half = 2 * math.pi * k / 14 + turn, .09 + .05 * (k % 2)
        draw.polygon([(cx, cy), *((cx + 900 * math.cos(a), cy + 900 * math.sin(a)) for a in (angle - half, angle + half))], fill=90)
    fade = Image.new("L", (RANK_W, RANK_H))
    fade.paste(Image.radial_gradient("L").resize((640, 640)).point(lambda v: max(0, 255 - int(v * 1.35))), (RANK_W // 2 - 320, COIN_Y - 320))
    mask = ImageChops.multiply(mask.filter(ImageFilter.GaussianBlur(5)).resize(fade.size), fade)
    return Image.composite(Image.new("RGB", fade.size, color), Image.new("RGB", fade.size), mask)


def _embers(im: Image.Image, embers, t: float, color, up: bool) -> Image.Image:
    """Des braises qui montent, ou des cendres qui tombent."""
    light = Image.new("RGB", im.size)
    draw = ImageDraw.Draw(light)
    for x, y, speed, r, phase in embers:
        cx = x * im.width + 12 * math.sin(2 * math.pi * (t + phase))
        cy = ((y + (-speed if up else speed) * t) % 1) * (im.height + 20) - 10
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_dark(color, .45 + .55 * abs(math.sin(math.pi * (t + phase)))))
    return ImageChops.screen(ImageChops.screen(im, light.filter(ImageFilter.GaussianBlur(5))), light)


def changement_de_cost(name: str, old_tier: str, new_tier: str, old_cost: float, new_cost: float, champion: str | None) -> Drawing:
    """L'écran de promotion du client LoL. En descente, le champion est terni et la pièce fendue."""
    up, color, size = new_cost > old_cost, TIERS[new_tier], (RANK_W, RANK_H)
    frame_color = (200, 170, 110) if up else (110, 118, 140)
    middle = RANK_W / 2

    base = _cover(_champion(champion), *size, y=0)
    if not up:
        base = ImageEnhance.Brightness(ImageEnhance.Color(base).enhance(.25)).enhance(.95)
    base = _tint(base, _dark(color, .8), .16)
    base.paste((3, 6, 16), (0, 0), _ramp(*size, [(0, 0), (.36, 10), (.66, 205), (1, 250)]))
    draw = ImageDraw.Draw(base)
    draw.rectangle((10, 10, RANK_W - 11, RANK_H - 11), outline=frame_color, width=2)
    draw.rectangle((16, 16, RANK_W - 17, RANK_H - 17), outline=_dark(frame_color, .45), width=1)
    for x in (13, RANK_W - 14):
        for y in (13, RANK_H - 14):
            _diamond(draw, x, y, 9, frame_color)

    words = Image.new("RGBA", size)
    name = lisible(name)
    _text(words, (middle, 448), name, _fit(name, 104, 620), anchor="ms")
    title, font = f"{'Promotion' if up else 'Rétrogradation'} en {new_tier}", _font(50)
    _text(words, (middle, 494), title, font, color, "ms")
    draw = ImageDraw.Draw(words)
    for side in (-1, 1):
        x = middle + side * (font.getlength(title) / 2 + 24)
        draw.line((x, 479, x + side * 86, 479), fill=frame_color, width=2)
        _diamond(draw, x, 479, 5, frame_color)
    _text(words, (middle, 520), f"Cost : de {points(old_cost)} à {points(new_cost)}", _small(18), (214, 220, 235), "ms", shadow=False)

    rng = random.Random(2)
    embers = [(rng.random(), rng.random(), rng.choice((1, 1, 2)), rng.uniform(1.5, 4), rng.random()) for _ in range(34)]
    frames = []
    for i in range(22):
        t = i / 22
        wave = math.sin(2 * math.pi * t)
        if up:
            im = ImageChops.screen(base, _rays(_dark(color, .9), 2 * math.pi / 7 * t))
            _halo(im, middle, COIN_Y, 190, color, .5 + .12 * wave)
        else:
            im = base.copy()
            _halo(im, middle, COIN_Y, 170, color, .25)
        im = _embers(im, embers, t, color if up else (150, 160, 185), up)
        coin = _coin(new_tier, 190 + int(6 * wave)) if up else _cracked(_coin(new_tier, 190, int(3 * wave)))
        _stick(im, coin, middle, COIN_Y + (0 if up else 3 * wave))
        im.paste(words, (0, 0), words)
        frames.append(im)
    tones = Image.new("RGB", size, _dark(color, .3))
    for x, tier in ((RANK_W * .28, old_tier), (RANK_W * .72, new_tier)):
        _stick(tones, _coin(tier, 200), x, RANK_H / 2)
    return _gif(frames, 85, tones)


def points(cost: float) -> str:
    """Un cost au centième, comme sur Shameless, à la française : « 3,60 »."""
    return f"{cost:.2f}".replace(".", ",")


# =========================
# BANDEAUX
# =========================

# début et fin du dégradé, puis les images : (nom, x, y, taille, rotation)
BANNERS = {
    "vote": ((150, 92, 44), (60, 32, 12), (("pq", 1130, 72, 110, 12), ("wc", 890, 190, 150, 0), ("caca", 1030, 160, 240, -6), ("mouche", 905, 66, 54, 20))),
    "pronostics": ((92, 58, 206), (34, 14, 92), (("boule", 930, 158, 220, -6), ("cible", 1100, 150, 180, 8))),
    "bonnes_reponses": ((18, 140, 96), (4, 52, 44), (("cible", 1000, 150, 240, 6), ("etoile", 1146, 64, 64, -14), ("etoile", 1140, 226, 70, 12))),
    "capitaine": ((38, 104, 226), (8, 24, 80), (("couronne", 1000, 150, 240, 8), ("etoile", 1140, 70, 64, 12), ("etoile", 850, 230, 56, -14))),
    "spectateurs": ((228, 70, 60), (70, 10, 24), (("yeux", 1000, 155, 220, -4), ("eclair", 1142, 80, 96, 10))),
}


def bandeau(kind: str, title: str, subtitle: str) -> Drawing:
    first, last, sprites = BANNERS[kind]
    im = _blend(1200, 300, first, last, vertical=False)
    _stripes(im, 120, 38, 36, 13)
    _halo(im, 980, 150, 300, WHITE, .22)
    for name, x, y, size, turn in sprites:
        _stick(im, _emoji(name, size, turn), x, y)
    _text(im, (44, 164), title, _fit(title, 132, 800))
    _text(im, (48, 232), subtitle, _small(38))
    return _png(im)


# =========================
# SECRET SANTA ET SECRET AID
# =========================

GIFT_H = 320


GIFT_INTRO = "Tu offres un cadeau à"
SIGNUP_INTRO = "Inscris-toi au"


def _gift_words(name: str, intro: str, soft, glow) -> Image.Image:
    words = Image.new("RGBA", (W, GIFT_H))
    _text(words, (28, 74), intro, _font(48), soft)
    name = lisible(name)
    font = _fit(name, 150, 380)
    _text(words, (26, min(196, 92 + .8 * font.size)), name, font, glow=glow)  # un nom long, donc petit, reste au-dessus du décor
    return words


def cadeau_santa(name: str, intro: str = GIFT_INTRO) -> Drawing:
    """Tirage et inscriptions : la neige tombe et le cadeau gigote."""
    base = _blend(W, GIFT_H, (206, 38, 50), (96, 10, 24))
    _halo(base, 500, 150, 260, (255, 170, 110), .5)
    snow = Image.new("L", (W * 2, GIFT_H * 2))
    draw = ImageDraw.Draw(snow)
    draw.ellipse((-300, 500, 900, 1100), fill=255)
    draw.ellipse((500, 530, 1700, 1200), fill=255)
    base.paste((244, 248, 255), (0, 0), snow.resize((W, GIFT_H), Image.LANCZOS))
    for x, y, size in ((410, 220, 130), (594, 232, 118)):
        _stick(base, _emoji("sapin", size), x, y)
    words = _gift_words(name, intro, (255, 222, 200), (255, 120, 60))

    rng = random.Random(5)
    flakes = [(rng.random(), rng.random(), rng.choice((1, 1, 2)), rng.uniform(1.5, 4.5), rng.random()) for _ in range(80)]
    frames = []
    for i in range(24):
        t = i / 24
        im = base.copy()
        _stick(im, _emoji("cadeau", 150, round(8 * math.sin(4 * math.pi * t)) if t < .5 else 0), 500, 212)
        draw = ImageDraw.Draw(im)
        for x, y, speed, r, phase in flakes:
            cx, cy = x * W + 9 * math.sin(2 * math.pi * (t + phase)), ((y + speed * t) % 1) * (GIFT_H + 10) - 5
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=WHITE)
        im.paste(words, (0, 0), words)
        frames.append(im)
    return _gif(frames, 90)


@lru_cache(maxsize=1)
def _green_gift() -> Image.Image:
    """Le cadeau, ruban vert : rouge et or feraient Noël."""
    gift = _emoji("cadeau", 150)
    hue, saturation, value = gift.convert("RGB").convert("HSV").split()
    ribbon = hue.point(lambda v: 255 if v < 14 or v > 205 else 0)
    green = Image.merge("HSV", (Image.new("L", gift.size, 108), saturation.point(lambda v: int(v * .85)), value.point(lambda v: int(v * .72)))).convert("RGB")
    out = Image.composite(green, gift.convert("RGB"), ribbon)
    out.putalpha(gift.getchannel("A"))
    return out


def _lantern(size: int) -> Image.Image:
    """Un fanous en or, vitres allumées. L'anneau est en haut au centre : c'est là qu'il pend."""
    s, w, h = 4, size, int(size * 1.7)
    im = Image.new("RGBA", (w * s, h * s))
    draw = ImageDraw.Draw(im)
    gold, dark = (240, 190, 84, 255), (150, 98, 26, 255)

    def shape(points, fill):
        draw.polygon([(x * w * s, y * h * s) for x, y in points], fill=fill)

    draw.ellipse((.41 * w * s, 0, .59 * w * s, .11 * h * s), outline=gold, width=int(.03 * w * s))
    draw.pieslice((.24 * w * s, .11 * h * s, .76 * w * s, .5 * h * s), 180, 360, fill=gold)
    draw.pieslice((.5 * w * s, .11 * h * s, .76 * w * s, .5 * h * s), 270, 360, fill=(214, 156, 56, 255))
    shape([(.14, .3), (.86, .3), (.8, .36), (.2, .36)], dark)
    shape([(.2, .36), (.8, .36), (.92, .58), (.74, .84), (.26, .84), (.08, .58)], gold)
    for a, b, c, d, e, f in ((.23, .36, .13, .27, .36, .3), (.38, .62, .35, .65, .38, .62), (.64, .77, .7, .87, .64, .7)):
        shape([(a, .39), (b, .39), (d if c < .5 else d, .58), (f, .81), (e, .81), (c, .58)], (255, 226, 130, 255))
    shape([(.22, .84), (.78, .84), (.7, .9), (.3, .9)], dark)
    shape([(.42, .9), (.58, .9), (.5, 1)], gold)
    return im.resize((w, h), Image.LANCZOS)


def _swing(im: Image.Image, sprite: Image.Image, x: float, cord: int, angle: float) -> None:
    """La lanterne pend en (x, cord) au bout d'un fil fixé au bord haut, et se balance autour de ce bord."""
    reach = cord + sprite.height
    canvas = Image.new("RGBA", (2 * reach, 2 * reach))
    ImageDraw.Draw(canvas).line((reach, reach, reach, reach + cord + 4), fill=(214, 166, 74, 255), width=2)
    canvas.paste(sprite, (reach - sprite.width // 2, reach + cord), sprite)
    canvas = canvas.rotate(angle, Image.BICUBIC)
    a = math.radians(angle)
    _halo(im, x + math.sin(a) * (cord + sprite.height * .6), math.cos(a) * (cord + sprite.height * .6), int(sprite.width * 1.5), (255, 190, 80), .5)
    im.paste(canvas, (int(x - reach), -reach), canvas)


def cadeau_aid(name: str, intro: str = GIFT_INTRO) -> Drawing:
    """Tirage et inscriptions : nuit verte, croissant, lanternes qui se balancent et étoiles qui scintillent."""
    base = _blend(W, GIFT_H, (4, 46, 48), (14, 116, 88))
    k = 3
    pattern = Image.new("L", (W * k, GIFT_H * k))  # étoiles à huit branches, à peine visibles
    draw = ImageDraw.Draw(pattern)
    for row in range(5):
        for column in range(9):
            cx, cy = (column * 84 + 42 * (row % 2)) * k, (row * 84 + 20) * k
            for turn in (0, 45):
                draw.polygon([(cx + 30 * k * math.cos(math.radians(turn + q)), cy + 30 * k * math.sin(math.radians(turn + q)))
                              for q in (0, 90, 180, 270)], outline=26, width=2 * k)
    base.paste(GOLD, (0, 0), pattern.resize((W, GIFT_H), Image.LANCZOS))
    _halo(base, 520, 90, 230, (255, 214, 130), .42)
    moon = Image.new("L", (160 * k, 160 * k))
    draw = ImageDraw.Draw(moon)
    draw.ellipse((6 * k, 6 * k, 154 * k, 154 * k), fill=255)
    draw.ellipse((44 * k, -2 * k, 168 * k, 122 * k), fill=0)
    base.paste(_blend(160, 160, (255, 236, 170), (224, 160, 52)), (420, 22), moon.resize((160, 160), Image.LANCZOS))

    city = Image.new("L", (W * k, GIFT_H * k))  # coupoles et minarets
    draw = ImageDraw.Draw(city)

    def dome(x, y, r):
        draw.pieslice(((x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k), 180, 360, fill=255)
        draw.polygon([((x - r * .3) * k, (y - r * .93) * k), ((x + r * .3) * k, (y - r * .93) * k), (x * k, (y - r * 1.45) * k)], fill=255)
        draw.rectangle(((x - r) * k, y * k, (x + r) * k, GIFT_H * k), fill=255)

    def minaret(x, y):
        draw.rectangle(((x - 7) * k, y * k, (x + 7) * k, GIFT_H * k), fill=255)
        draw.rectangle(((x - 11) * k, (y + 18) * k, (x + 11) * k, (y + 24) * k), fill=255)
        draw.polygon([((x - 9) * k, y * k), ((x + 9) * k, y * k), (x * k, (y - 26) * k)], fill=255)

    for x, y, r in ((60, 290, 34), (150, 276, 48), (250, 292, 30), (395, 286, 36), (500, 262, 62), (606, 288, 34)):
        dome(x, y, r)
    for x, y in ((8, 246), (205, 238), (330, 252), (430, 214), (572, 214)):
        minaret(x, y)
    draw.rectangle((0, 300 * k, W * k, GIFT_H * k), fill=255)
    base.paste((2, 30, 34), (0, 0), city.resize((W, GIFT_H), Image.LANCZOS))
    words = _gift_words(name, intro, (255, 230, 170), (240, 170, 50))
    big, little = _lantern(62), _lantern(44)

    rng = random.Random(12)
    stars = [(rng.uniform(0, W), rng.uniform(6, 205), rng.uniform(1.5, 4.5), rng.random(), rng.choice((1, 2))) for _ in range(46)]
    frames = []
    for i in range(24):
        t = i / 24
        im = base.copy()
        draw = ImageDraw.Draw(im)
        for x, y, r, phase, speed in stars:
            r *= .35 + .65 * abs(math.sin(math.pi * (speed * t + phase)))
            draw.polygon([(x, y - r * 2), (x + r * .5, y - r * .5), (x + r * 2, y), (x + r * .5, y + r * .5),
                          (x, y + r * 2), (x - r * .5, y + r * .5), (x - r * 2, y), (x - r * .5, y - r * .5)], fill=(255, 238, 190))
        sway = math.sin(2 * math.pi * t)
        _swing(im, little, 446, 26, -5 * sway)
        _swing(im, big, 598, 44, 6 * sway)
        _stick(im, _green_gift(), 508, 236 - 6 * abs(sway))
        im.paste(words, (0, 0), words)
        frames.append(im)
    return _gif(frames, 90)
