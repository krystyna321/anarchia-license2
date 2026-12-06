# Bot powitań: tworzy kanał #powitania i pisze, kto wszedł na serwer i kto go zaprosił.
# Wymaga: Python 3.10+, pip install -r requirements.txt
# Token wpisz do pliku .env (DISCORD_TOKEN=...) albo ustaw zmienną środowiskową.

import asyncio
import json
import os
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# Uruchomiony w tle (pythonw) nie ma okienka – wszystko zapisujemy do bot.log
if sys.stdout is None or sys.stderr is None:
    _log = open(os.path.join(HERE, "bot.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = _log

# Tylko jedna kopia bota naraz (inaczej powitania byłyby podwójne)
_lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    _lock.bind(("127.0.0.1", 48712))
except OSError:
    print("Bot już działa – druga kopia się nie uruchomi.")
    sys.exit(0)

import discord

from welcome_image import make_welcome_image

# --- ustawienia ---------------------------------------------------------------
CHANNEL_NAME = os.getenv("WELCOME_CHANNEL", "👋・powitania")
ROLE_NAME = os.getenv("JOIN_ROLE", "Klient")
OLD_ROLE_NAME = "Gracz"   # dawna nazwa roli – przy starcie zmieniana na ROLE_NAME
KOSMO_ROLE = os.getenv("KOSMO_ROLE", "KOSMO")   # ranga dla tych, co kupili rynek
TICKET_PANEL_CHANNEL = os.getenv("TICKET_CHANNEL", "🎫・stwórz-ticket")
TICKET_CATEGORY = os.getenv("TICKET_CATEGORY", "Tickety")
# opcjonalnie rola obsługi (np. "Support"), która widzi tickety; admini widzą zawsze
SUPPORT_ROLE = os.getenv("SUPPORT_ROLE", "")

TICKET_TYPES = {
    "pomoc":       ("Pomoc",          "❓", discord.ButtonStyle.primary),
    "pomoc-mod":   ("Pomoc z modem",  "🛠️", discord.ButtonStyle.secondary),
    "zakup-moda":  ("Zakup moda",     "💰", discord.ButtonStyle.success),
}


def load_env(path=".env"):
    """Prosty odczyt pliku .env (bez dodatkowych bibliotek)."""
    here = os.path.dirname(os.path.abspath(__file__))
    full = os.path.join(here, path)
    if not os.path.exists(full):
        return
    with open(full, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


load_env()
TOKEN = os.getenv("DISCORD_TOKEN")

intents = discord.Intents.default()
intents.members = True   # trzeba też włączyć "Server Members Intent" w Developer Portal
intents.invites = True


def message_content_enabled() -> bool:
    """Czy w Developer Portal włączono 'Message Content Intent' (bez tego bot nie widzi treści/plików)."""
    import json
    import urllib.request
    try:
        req = urllib.request.Request("https://discord.com/api/v10/applications/@me",
                                     headers={"Authorization": f"Bot {TOKEN}",
                                              "User-Agent": "DiscordBot (local, 1.0)"})
        flags = json.load(urllib.request.urlopen(req, timeout=10))["flags"]
        return bool(flags & (1 << 18) or flags & (1 << 19))
    except Exception:
        return False


MESSAGE_CONTENT = bool(TOKEN) and message_content_enabled()
intents.message_content = MESSAGE_CONTENT
if not MESSAGE_CONTENT:
    print("Message Content Intent wyłączony – blokada plików .gif w ticketach nie działa "
          "(osadzanie linków i tak jest zablokowane).")
client = discord.Client(intents=intents)

# guild_id -> {kod_zaproszenia: (liczba_użyć, autor)}
invite_cache: dict[int, dict[str, tuple[int, discord.abc.User | None]]] = {}
vanity_cache: dict[int, int] = {}


# Zaproszenia podmienione przez bota (bo prowadziły na ukryty kanał):
# {"codes": {kod: id_prawdziwego_autora}, "carried": {id_autora: użycia_ze_starych_linków}}
INVITE_MAP_FILE = os.path.join(HERE, "zaproszenia.json")


def load_invite_map() -> dict:
    try:
        with open(INVITE_MAP_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return {"codes": data.get("codes", {}), "carried": data.get("carried", {}),
                "joins": data.get("joins", {})}
    except (OSError, ValueError):
        return {"codes": {}, "carried": {}, "joins": {}}


def save_invite_map():
    with open(INVITE_MAP_FILE, "w", encoding="utf-8") as f:
        json.dump(invite_map, f, indent=1)
    # kopia na Discordzie – na hostingu (Render) pliki znikają przy każdym restarcie
    try:
        asyncio.get_running_loop().create_task(backup_invite_map())
    except RuntimeError:
        pass


invite_map = load_invite_map()

# --- KOPIA DANYCH NA DISCORDZIE ------------------------------------------------
# Ukryty kanał widoczny tylko dla bota (i adminów). Trzyma zaproszenia.json jako załącznik.
DATA_CHANNEL = os.getenv("DATA_CHANNEL", "🔒・bot-dane")
data_channels: dict[int, discord.TextChannel] = {}


async def get_data_channel(guild: discord.Guild) -> discord.TextChannel | None:
    ch = data_channels.get(guild.id) or discord.utils.get(guild.text_channels, name=DATA_CHANNEL)
    if ch is None:
        try:
            ch = await guild.create_text_channel(
                DATA_CHANNEL, topic="Dane bota – nie usuwać",
                overwrites={guild.default_role: discord.PermissionOverwrite(view_channel=False),
                            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                                  attach_files=True, read_message_history=True)})
            print(f"[{guild.name}] Utworzono kanał #{DATA_CHANNEL}")
        except discord.HTTPException as e:
            print(f"[{guild.name}] Nie mogę utworzyć kanału #{DATA_CHANNEL}: {e}")
            return None
    data_channels[guild.id] = ch
    return ch


async def restore_invite_map(guild: discord.Guild):
    """Po starcie: jeśli na Discordzie jest kopia, łączymy ją z lokalnym plikiem."""
    ch = await get_data_channel(guild)
    if ch is None:
        return
    try:
        async for msg in ch.history(limit=20):
            if msg.author == guild.me and msg.attachments:
                data = json.loads(await msg.attachments[0].read())
                for key in ("codes", "carried"):
                    for k, v in data.get(key, {}).items():
                        invite_map[key].setdefault(k, v)
                for k, v in data.get("joins", {}).items():
                    invite_map["joins"][k] = max(v, invite_map["joins"].get(k, 0))
                with open(INVITE_MAP_FILE, "w", encoding="utf-8") as f:
                    json.dump(invite_map, f, indent=1)
                print(f"[{guild.name}] Wczytano kopię zaproszeń z #{DATA_CHANNEL}")
                return
    except (discord.HTTPException, ValueError) as e:
        print(f"[{guild.name}] Nie mogę wczytać kopii zaproszeń: {e}")
        return
    # brak kopii – wysyłamy obecny plik
    if invite_map["codes"] or invite_map["carried"]:
        await backup_invite_map()


async def backup_invite_map():
    import io
    for guild in client.guilds:
        ch = await get_data_channel(guild)
        if ch is None:
            continue
        payload = json.dumps(invite_map, indent=1).encode("utf-8")
        try:
            await ch.send(file=discord.File(io.BytesIO(payload), filename="zaproszenia.json"))
            # zostawiamy tylko najnowszą kopię
            olds = [m async for m in ch.history(limit=20) if m.author == guild.me]
            for m in olds[1:]:
                await m.delete()
        except discord.HTTPException as e:
            print(f"[{guild.name}] Nie mogę zapisać kopii zaproszeń: {e}")


# --- PODTRZYMANIE HOSTINGU -----------------------------------------------------
# Darmowy Render usypia serwis po 15 min bez ruchu. Bot co 10 min odpytuje własny adres.
async def keep_alive():
    url = os.getenv("RENDER_EXTERNAL_URL")
    if not url:
        return
    import urllib.request
    while True:
        await asyncio.sleep(600)
        try:
            await asyncio.to_thread(lambda: urllib.request.urlopen(url, timeout=30).read())
        except Exception as e:
            print(f"Keep-alive nie zadziałał: {e}")


def real_inviter(guild: discord.Guild, code: str, who):
    """Autor zaproszenia – dla podmienionych linków ten, kto zrobił oryginał, a nie bot."""
    uid = invite_map["codes"].get(code)
    if uid is None:
        return who
    return guild.get_member(int(uid)) or client.get_user(int(uid)) or who


def people_count(guild: discord.Guild) -> int:
    """Ile osób (bez botów) jest teraz na serwerze – to numer nowej osoby w powitaniu."""
    return sum(1 for m in guild.members if not m.bot)


def carried_uses(user_id: int) -> int:
    return invite_map["carried"].get(str(user_id), 0)


async def snapshot_invites(guild: discord.Guild):
    try:
        invites = await guild.invites()
    except discord.Forbidden:
        print(f"[{guild.name}] Brak uprawnienia 'Zarządzanie serwerem' – nie widzę zaproszeń.")
        return {}
    return {i.code: (i.uses or 0, real_inviter(guild, i.code, i.inviter)) for i in invites}


async def fix_hidden_invite(guild: discord.Guild, invite: discord.Invite):
    """Zaproszenie na kanał, którego nie widzi @everyone, pokazuje się nowym osobom jako
    'wygasłe'. Robimy takie samo zaproszenie na kanał weryfikacji i usuwamy stare."""
    ch = guild.get_channel(invite.channel.id) if invite.channel else None
    if ch is None or ch.permissions_for(guild.default_role).view_channel:
        return
    target = discord.utils.get(guild.text_channels, name=VERIFY_CHANNEL)
    if target is None or not target.permissions_for(guild.default_role).view_channel:
        return
    owner = real_inviter(guild, invite.code, invite.inviter)
    try:
        new = await target.create_invite(max_age=invite.max_age if 0 < (invite.max_age or 0) <= 604800 else 0, max_uses=invite.max_uses or 0,
                                         temporary=bool(invite.temporary), unique=True,
                                         reason=f"Podmiana zaproszenia {invite.code} ({owner})")
    except discord.HTTPException as e:
        print(f"[{guild.name}] Nie mogę zrobić zaproszenia na #{target.name}: {e}")
        return
    if owner:
        invite_map["codes"][new.code] = str(owner.id)
        if invite.uses:
            invite_map["carried"][str(owner.id)] = carried_uses(owner.id) + invite.uses
    invite_map["codes"].pop(invite.code, None)
    save_invite_map()
    cache = invite_cache.setdefault(guild.id, {})
    cache[new.code] = (0, owner)
    cache.pop(invite.code, None)
    try:
        await invite.delete(reason="Prowadziło na ukryty kanał – podmienione")
    except discord.HTTPException as e:
        print(f"[{guild.name}] Nie mogę usunąć zaproszenia {invite.code}: {e}")
    print(f"[{guild.name}] Podmieniono zaproszenie {invite.code} (#{ch.name}) -> {new.code} dla {owner}")


async def get_vanity_uses(guild: discord.Guild):
    if "VANITY_URL" not in guild.features:
        return None
    try:
        v = await guild.vanity_invite()
        return v.uses if v else None
    except discord.HTTPException:
        return None


async def get_welcome_channel(guild: discord.Guild) -> discord.TextChannel | None:
    ch = discord.utils.get(guild.text_channels, name=CHANNEL_NAME)
    if ch:
        return ch
    try:
        overwrites = {
            # wszyscy widzą, ale nie mogą pisać
            guild.default_role: discord.PermissionOverwrite(view_channel=True, send_messages=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True),
        }
        ch = await guild.create_text_channel(CHANNEL_NAME, overwrites=overwrites,
                                             topic="Tu pojawiają się nowe osoby na serwerze 👋")
        print(f"[{guild.name}] Utworzono kanał #{CHANNEL_NAME}")
        return ch
    except discord.Forbidden:
        print(f"[{guild.name}] Brak uprawnienia 'Zarządzanie kanałami' – nie mogę utworzyć kanału.")
        return None


async def get_join_role(guild: discord.Guild) -> discord.Role | None:
    role = discord.utils.get(guild.roles, name=ROLE_NAME)
    if role:
        return role
    try:
        old = discord.utils.get(guild.roles, name=OLD_ROLE_NAME)
        if old:
            await old.edit(name=ROLE_NAME, reason="Zmiana nazwy roli")
            print(f"[{guild.name}] Zmieniono nazwę roli {OLD_ROLE_NAME} -> {ROLE_NAME}")
            return old
        role = await guild.create_role(name=ROLE_NAME, reason="Rola dla nowych osób")
        print(f"[{guild.name}] Utworzono rolę {ROLE_NAME}")
        return role
    except discord.Forbidden:
        print(f"[{guild.name}] Brak uprawnienia 'Zarządzanie rolami' – nie mogę utworzyć roli {ROLE_NAME}.")
        return None


async def give_join_role(member: discord.Member):
    role = await get_join_role(member.guild)
    if role is None:
        return
    try:
        await member.add_roles(role, reason="Automatyczna rola po wejściu")
    except discord.Forbidden:
        print(f"[{member.guild.name}] Nie mogę dać roli {ROLE_NAME} – przesuń rolę bota "
              f"wyżej niż {ROLE_NAME} w Ustawieniach serwera → Role.")


async def give_role_to_everyone(guild: discord.Guild):
    """Daje rolę Klient wszystkim graczom (nie botom), którzy jej jeszcze nie mają."""
    role = await get_join_role(guild)
    if role is None:
        return
    n = 0
    for m in guild.members:
        if m.bot or role in m.roles:
            continue
        try:
            await m.add_roles(role, reason="Rola Klient dla każdego gracza")
            n += 1
        except discord.Forbidden:
            print(f"[{guild.name}] Nie mogę dać roli {ROLE_NAME} – przesuń rolę bota wyżej.")
            return
    if n:
        print(f"[{guild.name}] Nadano rolę {ROLE_NAME} {n} osobom")


async def get_kosmo_role(guild: discord.Guild) -> discord.Role | None:
    role = discord.utils.get(guild.roles, name=KOSMO_ROLE)
    if role:
        return role
    try:
        role = await guild.create_role(name=KOSMO_ROLE, color=discord.Color.gold(), hoist=True,
                                       reason="Ranga dla kupujących rynek")
        print(f"[{guild.name}] Utworzono rolę {KOSMO_ROLE}")
        # nad rolą Klient, ale pod rolą bota (inaczej bot nie mógłby jej nadawać)
        klient = discord.utils.get(guild.roles, name=ROLE_NAME)
        if klient and klient.position + 1 < guild.me.top_role.position:
            await role.edit(position=klient.position + 1)
        return role
    except discord.HTTPException:
        print(f"[{guild.name}] Nie mogę utworzyć roli {KOSMO_ROLE} (brak 'Zarządzanie rolami').")
        return None


KOSMO_CHANNEL = os.getenv("KOSMO_CHANNEL", "🚀・strefa-kosmo")
KOSMO_CHAT_CHANNEL = os.getenv("KOSMO_CHAT_CHANNEL", "💬・kosmo-czat")
KOSMO_HOWTO_CHANNEL = os.getenv("KOSMO_HOWTO_CHANNEL", "📥・jak-wgrać")
KOSMO_CHANNELS = {   # kanały tylko dla rangi KOSMO: nazwa -> temat
    KOSMO_CHANNEL: "Kanał tylko dla posiadaczy rangi KOSMO 🚀",
    KOSMO_CHAT_CHANNEL: "Czat tylko dla rangi KOSMO 💬",
    KOSMO_HOWTO_CHANNEL: "Instrukcja, jak wgrać moda 📥",
}
KOSMO_READONLY = {KOSMO_HOWTO_CHANNEL}   # KOSMO tylko czyta, piszą admini
KOSMO_CATEGORY = os.getenv("KOSMO_CATEGORY", "🚀 STREFA KOSMO")


def with_mod(guild: discord.Guild, overwrites: dict) -> dict:
    """Dokłada do uprawnień kanału dostęp dla Chat-Moda (żeby go nie kasować przy poprawianiu)."""
    mod = discord.utils.get(guild.roles, name=os.getenv("MOD_ROLE", "Chat-Mod"))
    if mod is None:
        return overwrites
    return {**overwrites, mod: discord.PermissionOverwrite(view_channel=True)}


async def setup_kosmo_channel(guild: discord.Guild):
    """Kanał widoczny tylko dla rangi KOSMO (i adminów)."""
    role = await get_kosmo_role(guild)
    if role is None:
        return
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        role: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                          read_message_history=True, attach_files=True, embed_links=True),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
    }
    readonly_overwrites = {
        **overwrites,
        role: discord.PermissionOverwrite(view_channel=True, send_messages=False,
                                          read_message_history=True, add_reactions=True),
    }
    for name, topic in KOSMO_CHANNELS.items():
        ow = with_mod(guild, readonly_overwrites if name in KOSMO_READONLY else overwrites)
        try:
            ch = discord.utils.get(guild.text_channels, name=name)
            if ch is None:
                await guild.create_text_channel(name, overwrites=ow, topic=topic)
                print(f"[{guild.name}] Utworzono kanał #{name}")
            elif ch.overwrites != ow:
                await ch.edit(overwrites=ow)
        except discord.Forbidden:
            print(f"[{guild.name}] Nie mogę utworzyć kanału #{name} (brak 'Zarządzanie kanałami').")


CLIENT_CATEGORY = os.getenv("CLIENT_CATEGORY", "🛒 STREFA KLIENTA")
PROOFS_CHANNEL = os.getenv("PROOFS_CHANNEL", "✅・proofs")
PRICE_CHANNEL = os.getenv("PRICE_CHANNEL", "💲・cena-moda")
CONFIG_PRICE_CHANNEL = os.getenv("CONFIG_PRICE_CHANNEL", "⚙️・cena-configu")
PAYMENT_CHANNEL = os.getenv("PAYMENT_CHANNEL", "💳・metody-płatności")
LEGIT_CHANNEL = os.getenv("LEGIT_CHANNEL", "🤝・legit-checki")
INVITES_CHANNEL = os.getenv("INVITES_CHANNEL", "🎁・za-zaproszenia")
SCAN_CHANNEL = os.getenv("SCAN_CHANNEL", "🛡️・skan-moda")


async def setup_client_zone(guild: discord.Guild):
    """Strefa klienta: wszyscy widzą; w proofs piszą kupujący (KOSMO), cenę moda tylko właściciel/admini."""
    kosmo = await get_kosmo_role(guild)
    ver = await get_verify_role(guild)
    readonly = discord.PermissionOverwrite(view_channel=True, send_messages=False,
                                           add_reactions=True, read_message_history=True)
    hidden = discord.PermissionOverwrite(view_channel=False) if ver else readonly
    bot_ow = discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True)
    channels = {
        PROOFS_CHANNEL: ("Dowody zakupów i opinie kupujących ✅", {
            guild.default_role: hidden,
            **({ver: readonly} if ver else {}),
            guild.me: bot_ow,
            **({kosmo: discord.PermissionOverwrite(send_messages=True, attach_files=True,
                                                   embed_links=True)} if kosmo else {}),
        }),
        LEGIT_CHANNEL: ("Legit checki 🤝", {   # piszą tylko właściciel i admini
            guild.default_role: hidden,
            **({ver: readonly} if ver else {}),
            guild.me: bot_ow,
        }),
        PRICE_CHANNEL: ("Aktualna cena moda 💲", {
            guild.default_role: hidden,
            **({ver: readonly} if ver else {}),
            guild.me: bot_ow,
        }),
        CONFIG_PRICE_CHANNEL: ("Aktualna cena configu ⚙️", {
            guild.default_role: hidden,
            **({ver: readonly} if ver else {}),
            guild.me: bot_ow,
        }),
        PAYMENT_CHANNEL: ("Jak można zapłacić 💳", {
            guild.default_role: hidden,
            **({ver: readonly} if ver else {}),
            guild.me: bot_ow,
        }),
        INVITES_CHANNEL: ("Nagrody za zaproszenia 🎁", {
            guild.default_role: hidden,
            **({ver: readonly} if ver else {}),
            guild.me: bot_ow,
        }),
        SCAN_CHANNEL: ("Skan moda – mod jest bezpieczny 🛡️", {
            guild.default_role: hidden,
            **({ver: readonly} if ver else {}),
            guild.me: bot_ow,
        }),
    }
    for name, (topic, overwrites) in channels.items():
        overwrites = with_mod(guild, overwrites)
        try:
            ch = discord.utils.get(guild.text_channels, name=name)
            if ch is None:
                await guild.create_text_channel(name, overwrites=overwrites, topic=topic)
                print(f"[{guild.name}] Utworzono kanał #{name}")
            elif ch.overwrites != overwrites:
                await ch.edit(overwrites=overwrites)
        except discord.Forbidden:
            print(f"[{guild.name}] Nie mogę utworzyć kanału #{name} (brak 'Zarządzanie kanałami').")


ANARCHIA_EMOJI_NAME = os.getenv("ANARCHIA_EMOJI", "anarchia")   # własna emotka z logo, jeśli jest


def anarchia_emoji(guild: discord.Guild) -> str:
    emo = discord.utils.get(guild.emojis, name=ANARCHIA_EMOJI_NAME)
    return str(emo) if emo else "⚔️"


def price_messages(guild: discord.Guild):
    """kanał -> (tytuł, treść) cennika"""
    a = anarchia_emoji(guild)
    return {
        PRICE_CHANNEL: ("💲 CENA MODA 💲",
                        f"# 💵 20 PLN 💵\n# {a} 200k na anarchia.gg {a}"),
        CONFIG_PRICE_CHANNEL: ("💲 CENA CONFIGU 💲",
                               f"# {a} 50k na anarchia.gg {a}"),
        PAYMENT_CHANNEL: ("💳 METODY PŁATNOŚCI 💳",
                          "# 🏦 PRZELEW\n# 💳 PSC\n# 📱 BLIK"),
    }


HOWTO_TEXT = (
    "**1️⃣ Pobierz .zip**\n"
    "Pobierz plik `.zip` z ticketa, na którym kupiłeś moda.\n\n"
    "**2️⃣ Wgraj moda**\n"
    "Wejdź w `%appdata%` → `.ogulniega/profile/mods`\n"
    "Wybierz wersję, na której grasz, i wrzuć tam moda z folderu `mods` z .zipa.\n\n"
    "**3️⃣ Config** *(tylko jeśli kupiłeś z configiem)*\n"
    "Te 3 pliki wrzuć do `.ogulniega/profile/config`\n"
    "⚠️ **Ważne:** żaden plik nie może mieć w nazwie cyferek!"
)


def info_messages(guild: discord.Guild):
    """Wiadomości, których pilnuje bot: kanał -> (tytuł, treść)"""
    return {
        KOSMO_HOWTO_CHANNEL: ("📥 JAK WGRAĆ MODA 📥", HOWTO_TEXT),
        INVITES_CHANNEL: ("🎁 ZA ZAPROSZENIA 🎁",
                          "# 📨 10 zaproszeń = MOD + CONFIG 🚀\n\n"
                          "Zaproś znajomych na serwer, a gdy uzbierasz **10 zaproszeń**, "
                          "otwórz ticket i odbierz nagrodę 🎫"),
    }


async def setup_price_message(guild: discord.Guild, messages=None):
    """Wysyła wiadomości-okienka na kanały (raz; poprawia, gdy treść się zmieni)."""
    for ch_name, (title, text) in (messages or price_messages(guild)).items():
        ch = discord.utils.get(guild.text_channels, name=ch_name)
        if ch is None:
            continue
        embed = discord.Embed(title=title, description=text, color=discord.Color.green())
        found = False
        async for msg in ch.history(limit=20):
            if msg.author == guild.me and msg.embeds:
                found = True
                if msg.embeds[0].description != text or msg.embeds[0].title != title:
                    await msg.edit(embed=embed)
                    print(f"[{guild.name}] Zaktualizowano cennik na #{ch.name}")
                break
        if found:
            continue
        try:
            msg = await ch.send(embed=embed)
            try:
                await msg.pin()
            except discord.HTTPException:
                pass
            print(f"[{guild.name}] Wysłano cennik na #{ch.name}")
        except discord.Forbidden:
            print(f"[{guild.name}] Nie mogę pisać na #{ch.name}.")


ADMIN_ROLE = os.getenv("ADMIN_ROLE", "Administracja")
MOD_ROLE = os.getenv("MOD_ROLE", "Chat-Mod")
MOD_PERMS = dict(
    view_channel=True, send_messages=True, read_message_history=True, add_reactions=True,
    embed_links=True, attach_files=True, use_external_emojis=True, use_application_commands=True,
    connect=True, speak=True, stream=True, use_voice_activation=True,
    # moderacja
    moderate_members=True,   # wyciszanie (timeout)
    kick_members=True, ban_members=True, manage_messages=True,
    mute_members=True, deafen_members=True, move_members=True, manage_nicknames=True,
)


async def setup_mod_role(guild: discord.Guild):
    """Rola Chat-Mod: widzi wszystkie czaty (bez ticketów i kanałów administracji), może wyciszać i banować."""
    role = discord.utils.get(guild.roles, name=MOD_ROLE)
    try:
        if role is None:
            role = await guild.create_role(name=MOD_ROLE, permissions=discord.Permissions(**MOD_PERMS),
                                           color=discord.Color.blue(), hoist=True, reason="Moderatorzy czatu")
            print(f"[{guild.name}] Utworzono rolę {MOD_ROLE}")
        else:
            perms = discord.Permissions(role.permissions.value)
            perms.update(**MOD_PERMS)
            if perms != role.permissions:
                await role.edit(permissions=perms, reason="Uprawnienia moderatorów")
    except discord.HTTPException as e:
        print(f"[{guild.name}] Problem z rolą {MOD_ROLE}: {e}")
        return

    n = 0
    for ch in guild.channels:
        cat = ch if isinstance(ch, discord.CategoryChannel) else ch.category
        if ((cat and cat.name == TICKET_CATEGORY) or "administracja" in ch.name.lower()
                or ch.name == VERIFY_CHANNEL):
            continue
        if ch.name == DATA_CHANNEL:
            if role in ch.overwrites:
                try:
                    await ch.set_permissions(role, overwrite=None, reason="Kanał danych bota")
                except discord.HTTPException:
                    pass
            continue
        ow = ch.overwrites_for(role)
        if ow.view_channel is True:
            continue
        ow.view_channel = True
        try:
            await ch.set_permissions(role, overwrite=ow, reason="Chat-Mod widzi wszystkie czaty")
            n += 1
        except discord.HTTPException as e:
            print(f"[{guild.name}] Nie mogę dać {MOD_ROLE} dostępu do #{ch.name}: {e}")
    if n:
        print(f"[{guild.name}] {MOD_ROLE} widzi teraz {n} nowych kanałów/kategorii")


async def setup_admin_role(guild: discord.Guild):
    """Rola Administracja (wszystkie uprawnienia) – właściciel serwera dostaje ją automatycznie."""
    role = discord.utils.get(guild.roles, name=ADMIN_ROLE)
    try:
        if role is None:
            role = await guild.create_role(name=ADMIN_ROLE, permissions=discord.Permissions.all(),
                                           color=discord.Color.red(), hoist=True,
                                           reason="Rola administracji")
            print(f"[{guild.name}] Utworzono rolę {ADMIN_ROLE}")
        owner = guild.owner or await guild.fetch_member(guild.owner_id)
        if role not in owner.roles:
            await owner.add_roles(role, reason="Właściciel serwera")
            print(f"[{guild.name}] Nadano rolę {ADMIN_ROLE} właścicielowi ({owner})")
    except discord.HTTPException as e:
        print(f"[{guild.name}] Problem z rolą {ADMIN_ROLE}: {e}")
        return

    # kolejność ról pod rolą bota: Administracja > KOSMO > Klient
    top = guild.me.top_role.position
    # tylko role pod rolą bota – wyższych bot nie może przesuwać
    order = [r for r in (discord.utils.get(guild.roles, name=n) for n in (ADMIN_ROLE, MOD_ROLE, KOSMO_ROLE, VERIFY_ROLE, ROLE_NAME))
             if r and r.position < top]
    if len(order) > 1 and top > len(order):
        wanted = {r: top - 1 - i for i, r in enumerate(order)}
        # przesuwamy tylko, gdy role są w złej kolejności względem siebie
        if sorted(order, key=lambda r: -r.position) != order:
            try:
                await guild.edit_role_positions(wanted, reason="Kolejność ról")
                print(f"[{guild.name}] Ustawiono kolejność ról")
            except discord.HTTPException as e:
                print(f"[{guild.name}] Nie mogę ustawić kolejności ról: {e}")
    elif len(order) > 1:
        print(f"[{guild.name}] Rola bota jest za nisko, żeby ułożyć role – przeciągnij ją na samą górę.")


# --- WERYFIKACJA ----------------------------------------------------------------
# Bez roli Zweryfikowany widać tylko kanał weryfikacji (nawet z rangą KOSMO).
# Po kliknięciu przycisku: rola Zweryfikowany -> widać kanały, na które pozwala ranga.
VERIFY_ROLE = os.getenv("VERIFY_ROLE", "zweryfikowany")
VERIFY_CHANNEL = os.getenv("VERIFY_CHANNEL", "✅・weryfikacja")
VERIFIED_PERMS = dict(
    view_channel=True, send_messages=True, read_message_history=True, add_reactions=True,
    embed_links=True, attach_files=True, use_external_emojis=True, use_application_commands=True,
    connect=True, speak=True, stream=True, use_voice_activation=True,
)


async def get_verify_role(guild: discord.Guild) -> discord.Role | None:
    role = discord.utils.get(guild.roles, name=VERIFY_ROLE)
    if role:
        return role
    try:
        role = await guild.create_role(name=VERIFY_ROLE, reason="Rola po weryfikacji")
        print(f"[{guild.name}] Utworzono rolę {VERIFY_ROLE}")
        return role
    except discord.HTTPException:
        print(f"[{guild.name}] Nie mogę utworzyć roli {VERIFY_ROLE} (brak 'Zarządzanie rolami').")
        return None


class VerifyPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Zweryfikuj się", emoji="✅", style=discord.ButtonStyle.success,
                       custom_id="verify:go")
    async def verify(self, interaction: discord.Interaction, button: discord.ui.Button):
        role = await get_verify_role(interaction.guild)
        if role is None:
            return await interaction.response.send_message("❌ Weryfikacja chwilowo nie działa.", ephemeral=True)
        if role in interaction.user.roles:
            return await interaction.response.send_message("Jesteś już zweryfikowany ✅", ephemeral=True)
        try:
            await interaction.user.add_roles(role, reason="Weryfikacja")
        except discord.Forbidden:
            print(f"[{interaction.guild.name}] Nie mogę dać roli {VERIFY_ROLE} – przesuń rolę bota wyżej.")
            return await interaction.response.send_message(
                "❌ Nie mogę nadać roli – napisz do administracji.", ephemeral=True)
        await interaction.response.send_message("✅ Zweryfikowano! Teraz widzisz cały serwer 🚀", ephemeral=True)


async def gate_channels(guild: discord.Guild, ver: discord.Role):
    """Każdy kanał, który widział @everyone, teraz widzi tylko rola Zweryfikowany.
    Kanały już ukryte (KOSMO, tickety) zostają bez zmian."""
    chans = sorted(guild.channels, key=lambda c: not isinstance(c, discord.CategoryChannel))
    n = 0
    for ch in chans:
        if ch.name == VERIFY_CHANNEL:
            continue
        ow = dict(ch.overwrites)
        ev = ow.get(guild.default_role, discord.PermissionOverwrite())
        if ev.view_channel is False:
            continue
        allow, deny = ev.pair()
        v = discord.PermissionOverwrite.from_pair(allow, deny)
        v.view_channel = True
        old_v = ow.get(ver)
        if old_v:
            for k, val in old_v:
                if val is not None and k != "view_channel":
                    setattr(v, k, val)
        ev.view_channel = False
        ow[guild.default_role] = ev
        ow[ver] = v
        try:
            await ch.edit(overwrites=ow, reason="Weryfikacja")
            n += 1
        except discord.HTTPException as e:
            print(f"[{guild.name}] Nie mogę zmienić uprawnień #{ch.name}: {e}")
    if n:
        print(f"[{guild.name}] Ukryto {n} kanałów/kategorii przed niezweryfikowanymi")


async def limit_invites_to_verify(guild: discord.Guild, ver: discord.Role):
    """Zabiera rolom (poza adminami) prawo do zaproszeń na całym serwerze – zostaje ono tylko
    na kanale weryfikacji. Discord robi wtedy zaproszenie właśnie tam, więc link zawsze działa."""
    for r in guild.roles:
        if (r.managed or r.permissions.administrator or r >= guild.me.top_role
                or not r.permissions.create_instant_invite):
            continue
        perms = discord.Permissions(r.permissions.value)
        perms.create_instant_invite = False
        try:
            await r.edit(permissions=perms, reason="Zaproszenia tylko z kanału weryfikacji")
            print(f"[{guild.name}] Rola {r.name}: zaproszenia tylko z #{VERIFY_CHANNEL}")
        except discord.HTTPException as e:
            print(f"[{guild.name}] Nie mogę zmienić roli {r.name}: {e}")
    # kanały, które same dają prawo do zaproszeń (poza weryfikacją) – zdejmujemy to
    for ch in guild.channels:
        if ch.name == VERIFY_CHANNEL:
            continue
        ow = dict(ch.overwrites)
        changed = False
        for target, o in ow.items():
            if o.create_instant_invite and not (isinstance(target, discord.Role) and target.permissions.administrator):
                o.create_instant_invite = None
                changed = True
        if changed:
            try:
                await ch.edit(overwrites=ow, reason="Zaproszenia tylko z kanału weryfikacji")
            except discord.HTTPException as e:
                print(f"[{guild.name}] Nie mogę zmienić uprawnień #{ch.name}: {e}")


VERIFY_TEXT = ("Kliknij przycisk poniżej, żeby się zweryfikować i zobaczyć resztę serwera.\n\n"
               "Klikając, akceptujesz regulamin serwera 📜")


async def setup_verification(guild: discord.Guild):
    ver = await get_verify_role(guild)
    if ver is None:
        return
    # zweryfikowani mogą pisać i rozmawiać (kanały tylko do czytania mają własne blokady)
    perms = discord.Permissions(ver.permissions.value)
    perms.update(**VERIFIED_PERMS)
    perms.create_instant_invite = False   # zaproszenia tylko z kanału weryfikacji (niżej)
    if perms != ver.permissions:
        try:
            await ver.edit(permissions=perms, reason="Uprawnienia zweryfikowanych")
            print(f"[{guild.name}] Ustawiono uprawnienia roli {VERIFY_ROLE}")
        except discord.HTTPException as e:
            print(f"[{guild.name}] Nie mogę ustawić uprawnień roli {VERIFY_ROLE}: {e}")
    await limit_invites_to_verify(guild, ver)
    try:
        ch = discord.utils.get(guild.text_channels, name=VERIFY_CHANNEL)
        # tylko przycisk – żadnego pisania, wątków, plików, komend ani reakcji
        no_write = dict(send_messages=False, add_reactions=False, attach_files=False, embed_links=False,
                        create_public_threads=False, create_private_threads=False,
                        send_messages_in_threads=False, use_application_commands=False,
                        send_voice_messages=False, send_polls=False, mention_everyone=False)
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=True, read_message_history=True,
                                                            create_instant_invite=True, **no_write),
            # zweryfikowani też widzą ten kanał – tylko z niego da się robić zaproszenia,
            # więc każdy link prowadzi na weryfikację i działa
            ver: discord.PermissionOverwrite(view_channel=True, read_message_history=True,
                                             create_instant_invite=True, **no_write),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True),
        }
        # pozostałe role (np. rola dla nowych, KOSMO) też nie mogą tu pisać
        for r in guild.roles:
            if (r.is_default() or r == ver or r.managed or r.permissions.administrator
                    or r >= guild.me.top_role):
                continue
            overwrites[r] = discord.PermissionOverwrite(create_instant_invite=True, **no_write)
        if ch is None:
            ch = await guild.create_text_channel(VERIFY_CHANNEL, overwrites=overwrites,
                                                 topic="Zweryfikuj się, żeby zobaczyć serwer ✅")
            print(f"[{guild.name}] Utworzono kanał #{VERIFY_CHANNEL}")
        elif ch.overwrites != overwrites:
            await ch.edit(overwrites=overwrites)
    except discord.Forbidden:
        print(f"[{guild.name}] Nie mogę utworzyć kanału weryfikacji (brak 'Zarządzanie kanałami').")
        return

    await gate_channels(guild, ver)

    async for msg in ch.history(limit=20):
        if msg.author == guild.me and msg.components:
            return
    embed = discord.Embed(title="✅ WERYFIKACJA", description=VERIFY_TEXT, color=discord.Color.green())
    try:
        await ch.send(embed=embed, view=VerifyPanel())
        print(f"[{guild.name}] Wysłano panel weryfikacji")
    except discord.Forbidden:
        print(f"[{guild.name}] Nie mogę pisać na #{ch.name}.")


# --- KOMENDY /kosmo -------------------------------------------------------------
tree = discord.app_commands.CommandTree(client)


@tree.command(name="kosmo", description="Nadaj rangę KOSMO graczowi, który kupił rynek")
@discord.app_commands.default_permissions(manage_roles=True)
@discord.app_commands.guild_only()
@discord.app_commands.describe(gracz="Komu dać rangę KOSMO")
async def kosmo_cmd(interaction: discord.Interaction, gracz: discord.Member):
    ver = discord.utils.get(interaction.guild.roles, name=VERIFY_ROLE)
    if ver and ver not in gracz.roles:
        return await interaction.response.send_message(
            f"❌ {gracz.mention} musi się najpierw zweryfikować na kanale weryfikacji.", ephemeral=True)
    role = await get_kosmo_role(interaction.guild)
    if role is None:
        return await interaction.response.send_message("❌ Nie mogę utworzyć roli KOSMO.", ephemeral=True)
    if role in gracz.roles:
        return await interaction.response.send_message(f"{gracz.mention} już ma {role.mention}.", ephemeral=True)
    try:
        await gracz.add_roles(role, reason=f"Zakup rynku – nadał(a) {interaction.user}")
    except discord.Forbidden:
        return await interaction.response.send_message(
            "❌ Nie mogę nadać tej roli – przesuń rolę bota wyżej niż KOSMO (Ustawienia serwera → Role).",
            ephemeral=True)
    await interaction.response.send_message(f"✅ {gracz.mention} dostał(a) rangę {role.mention}! 🚀")


@tree.command(name="kosmo-zabierz", description="Zabierz graczowi rangę KOSMO")
@discord.app_commands.default_permissions(manage_roles=True)
@discord.app_commands.guild_only()
@discord.app_commands.describe(gracz="Komu zabrać rangę KOSMO")
async def kosmo_remove_cmd(interaction: discord.Interaction, gracz: discord.Member):
    role = discord.utils.get(interaction.guild.roles, name=KOSMO_ROLE)
    if role is None or role not in gracz.roles:
        return await interaction.response.send_message(f"{gracz.mention} nie ma rangi KOSMO.", ephemeral=True)
    try:
        await gracz.remove_roles(role, reason=f"Zabrał(a) {interaction.user}")
    except discord.Forbidden:
        return await interaction.response.send_message("❌ Nie mogę zabrać tej roli – rola bota jest za nisko.",
                                                       ephemeral=True)
    await interaction.response.send_message(f"✅ Zabrano rangę KOSMO graczowi {gracz.mention}.", ephemeral=True)


# --- WŁASNE KANAŁY KOSMO Z WEBHOOKIEM ------------------------------------------
# /kosmo-kanal – gracz z rangą KOSMO tworzy swój prywatny kanał w strefie KOSMO
# i dostaje link do webhooka (widzi go tylko on). Kanał widzi właściciel + admini.
KOSMO_OWN_MAX = int(os.getenv("KOSMO_OWN_MAX", "3"))   # ile kanałów może mieć jedna osoba
KOSMO_OWN_PREFIX = "🔔・"
OWNER_PERMS = dict(view_channel=True, send_messages=True, read_message_history=True,
                   attach_files=True, embed_links=True, add_reactions=True,
                   manage_messages=True, manage_webhooks=True)


def own_kosmo_channels(guild: discord.Guild, user_id: int) -> list[discord.TextChannel]:
    cat = discord.utils.get(guild.categories, name=KOSMO_CATEGORY)
    if cat is None:
        return []
    return [c for c in cat.text_channels if f"kosmo-owner:{user_id}" in (c.topic or "")]


def kosmo_channel_owner(ch) -> int | None:
    topic = getattr(ch, "topic", None) or ""
    if "kosmo-owner:" not in topic:
        return None
    try:
        return int(topic.split("kosmo-owner:")[1].split()[0])
    except (ValueError, IndexError):
        return None


def has_kosmo(member: discord.Member) -> bool:
    return any(r.name == KOSMO_ROLE for r in member.roles)


async def make_webhook(ch: discord.TextChannel, name: str, who) -> str:
    # Discord nie pozwala na nazwy webhooków z "discord" / "clyde"
    name = (name or "").strip()[:80]
    if not name or "discord" in name.lower() or "clyde" in name.lower():
        name = "KOSMO"
    wh = await ch.create_webhook(name=name, reason=f"Webhook dla {who}")
    return wh.url


def webhook_reply(url: str) -> str:
    return (f"🔗 **Twój webhook** (nie pokazuj go nikomu – kto ma link, może pisać na kanale):\n"
            f"||{url}||")


@tree.command(name="kosmo-kanal", description="Stwórz swój kanał w strefie KOSMO z webhookiem")
@discord.app_commands.guild_only()
@discord.app_commands.describe(nazwa="Nazwa kanału", webhook="Nazwa webhooka (np. Auto Rynek)")
async def kosmo_channel_cmd(interaction: discord.Interaction, nazwa: str, webhook: str = "KOSMO"):
    guild, user = interaction.guild, interaction.user
    if not has_kosmo(user):
        return await interaction.response.send_message("❌ Tylko osoby z rangą KOSMO mogą tworzyć kanały.",
                                                       ephemeral=True)
    mine = own_kosmo_channels(guild, user.id)
    if len(mine) >= KOSMO_OWN_MAX:
        return await interaction.response.send_message(
            f"❌ Masz już {len(mine)}/{KOSMO_OWN_MAX} kanałów: {' '.join(c.mention for c in mine)}\n"
            f"Usuń któryś komendą `/kosmo-kanal-usun` (wpisz ją na tym kanale).", ephemeral=True)
    cat = discord.utils.get(guild.categories, name=KOSMO_CATEGORY)
    if cat is None:
        return await interaction.response.send_message("❌ Brak kategorii strefy KOSMO.", ephemeral=True)

    await interaction.response.defer(ephemeral=True)
    safe = "".join(c for c in nazwa.lower().replace(" ", "-") if c.isalnum() or c in "-_")[:40]
    safe = safe or "".join(c for c in user.name.lower() if c.isalnum())[:20] or "kanal"
    overwrites = with_mod(guild, {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True,
                                              manage_webhooks=True, manage_channels=True),
        user: discord.PermissionOverwrite(**OWNER_PERMS),
    })
    try:
        ch = await guild.create_text_channel(f"{KOSMO_OWN_PREFIX}{safe}", category=cat, overwrites=overwrites,
                                             topic=f"Kanał {user.display_name} 🚀 | kosmo-owner:{user.id}",
                                             reason=f"Własny kanał KOSMO {user}")
    except discord.HTTPException as e:
        print(f"[{guild.name}] Nie mogę utworzyć kanału KOSMO dla {user}: {e}")
        return await interaction.followup.send("❌ Nie udało się utworzyć kanału – napisz do administracji.",
                                               ephemeral=True)
    print(f"[{guild.name}] {user} utworzył(a) kanał #{ch.name}")
    try:
        url = await make_webhook(ch, webhook, user)
    except discord.HTTPException as e:
        print(f"[{guild.name}] Nie mogę utworzyć webhooka na #{ch.name}: {e}")
        return await interaction.followup.send(
            f"✅ Utworzono {ch.mention}, ale webhooka nie udało się zrobić (bot nie ma uprawnienia "
            f"'Zarządzanie webhookami').", ephemeral=True)
    await ch.send(f"{user.mention} to Twój kanał 🚀\n"
                  f"• `/kosmo-webhook` – nowy link do webhooka\n"
                  f"• `/kosmo-kanal-usun` – usuń ten kanał")
    await interaction.followup.send(f"✅ Utworzono kanał {ch.mention}\n\n{webhook_reply(url)}", ephemeral=True)


async def own_channel_or_error(interaction: discord.Interaction) -> discord.TextChannel | None:
    ch = interaction.channel
    owner = kosmo_channel_owner(ch)
    if owner is None:
        await interaction.response.send_message(
            "❌ Wpisz tę komendę na swoim kanale w strefie KOSMO.", ephemeral=True)
        return None
    if owner != interaction.user.id and not interaction.user.guild_permissions.manage_channels:
        await interaction.response.send_message("❌ To nie jest Twój kanał.", ephemeral=True)
        return None
    return ch


@tree.command(name="kosmo-webhook", description="Daj nowy link do webhooka na Twoim kanale KOSMO")
@discord.app_commands.guild_only()
@discord.app_commands.describe(nazwa="Nazwa webhooka (np. Auto Rynek)")
async def kosmo_webhook_cmd(interaction: discord.Interaction, nazwa: str = "KOSMO"):
    ch = await own_channel_or_error(interaction)
    if ch is None:
        return
    if not has_kosmo(interaction.user) and not interaction.user.guild_permissions.manage_channels:
        return await interaction.response.send_message("❌ Potrzebujesz rangi KOSMO.", ephemeral=True)
    try:
        url = await make_webhook(ch, nazwa, interaction.user)
    except discord.HTTPException as e:
        print(f"[{interaction.guild.name}] Nie mogę utworzyć webhooka na #{ch.name}: {e}")
        return await interaction.response.send_message("❌ Nie udało się utworzyć webhooka.", ephemeral=True)
    await interaction.response.send_message(webhook_reply(url), ephemeral=True)


@tree.command(name="zaproszenie", description="Twój stały link zaproszenia (prowadzi na weryfikację)")
@discord.app_commands.guild_only()
async def zaproszenie_cmd(interaction: discord.Interaction):
    """Działa na każdym kanale; link zawsze prowadzi na kanał weryfikacji i liczy się wpisującemu.
    Odpowiedź widzi tylko wpisujący – nic nie pojawia się na kanale."""
    guild, user = interaction.guild, interaction.user
    target = discord.utils.get(guild.text_channels, name=VERIFY_CHANNEL)
    if target is None:
        return await interaction.response.send_message("❌ Nie ma kanału weryfikacji.", ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    invite = None
    try:
        for inv in await guild.invites():
            if (inv.channel and inv.channel.id == target.id and not inv.max_age and not inv.max_uses
                    and not inv.temporary and invite_map["codes"].get(inv.code) == str(user.id)):
                invite = inv
                break
    except discord.HTTPException:
        pass
    if invite is None:
        try:
            invite = await target.create_invite(max_age=0, max_uses=0, unique=True,
                                                reason=f"/zaproszenie dla {user}")
        except discord.HTTPException as e:
            print(f"[{guild.name}] Nie mogę zrobić zaproszenia na #{target.name}: {e}")
            return await interaction.followup.send("❌ Nie udało się zrobić zaproszenia.", ephemeral=True)
        invite_map["codes"][invite.code] = str(user.id)
        save_invite_map()
        invite_cache.setdefault(guild.id, {})[invite.code] = (0, user)
    await interaction.followup.send(
        f"🔗 Twoje zaproszenie (stałe, bez limitu, liczy się Tobie – nowe osoby trafią od razu na "
        f"weryfikację):\n{invite.url}", ephemeral=True)


@tree.command(name="kosmo-kanal-usun",description="Usuń swój kanał KOSMO (wpisz na tym kanale)")
@discord.app_commands.guild_only()
async def kosmo_channel_delete_cmd(interaction: discord.Interaction):
    ch = await own_channel_or_error(interaction)
    if ch is None:
        return
    await interaction.response.send_message("🗑️ Kanał zostanie usunięty za 5 sekund...")
    await asyncio.sleep(5)
    try:
        await ch.delete(reason=f"Usunięty przez {interaction.user}")
    except discord.HTTPException as e:
        print(f"[{interaction.guild.name}] Nie mogę usunąć #{ch.name}: {e}")


@client.event
async def on_member_update(before: discord.Member, after: discord.Member):
    """Utrata rangi KOSMO = kanał znika i webhooki przestają działać; po odzyskaniu kanał wraca."""
    had, has = has_kosmo(before), has_kosmo(after)
    if had == has:
        return
    for ch in own_kosmo_channels(after.guild, after.id):
        try:
            if has:
                await ch.set_permissions(after, overwrite=discord.PermissionOverwrite(**OWNER_PERMS),
                                         reason="Odzyskana ranga KOSMO")
            else:
                await ch.set_permissions(after, overwrite=discord.PermissionOverwrite(view_channel=False),
                                         reason="Utrata rangi KOSMO")
                for wh in await ch.webhooks():
                    await wh.delete(reason="Utrata rangi KOSMO")
        except discord.HTTPException as e:
            print(f"[{after.guild.name}] Nie mogę zmienić dostępu do #{ch.name}: {e}")


# --- TICKETY -----------------------------------------------------------------

class TicketPanel(discord.ui.View):
    """Przyciski na kanale stwórz-ticket (działają też po restarcie bota)."""

    def __init__(self):
        super().__init__(timeout=None)
        for key, (label, emoji, style) in TICKET_TYPES.items():
            btn = discord.ui.Button(label=label, emoji=emoji, style=style, custom_id=f"ticket:{key}")
            btn.callback = self.make_callback(key)
            self.add_item(btn)

    @staticmethod
    def make_callback(key):
        async def callback(interaction: discord.Interaction):
            existing = find_open_ticket(interaction.guild, interaction.user, key)
            if existing:
                await interaction.response.send_message(f"Masz już otwarty ticket: {existing.mention}",
                                                        ephemeral=True)
                return
            if key == "zakup-moda":
                await interaction.response.send_message("💰 **Wybierz formę płatności:**",
                                                        view=PaymentChoice(), ephemeral=True)
            else:
                await interaction.response.send_modal(DescriptionModal(key))
        return callback


class DescriptionModal(discord.ui.Modal):
    """Formularz z opisem – dla 'Pomoc' i 'Pomoc z modem'."""

    def __init__(self, key: str):
        label, _, _ = TICKET_TYPES[key]
        super().__init__(title=label)
        self.key = key
        self.opis = discord.ui.TextInput(
            label="Opisz, w czym potrzebujesz pomocy",
            style=discord.TextStyle.paragraph,
            placeholder="Np. mod się nie uruchamia, wyskakuje błąd ...",
            min_length=10, max_length=1000,
        )
        self.add_item(self.opis)

    async def on_submit(self, interaction: discord.Interaction):
        await create_ticket(interaction, self.key, {"📝 Opis": self.opis.value})


class PaymentChoice(discord.ui.View):
    """Wybór płatności przy 'Zakup moda' (widzi go tylko klikający)."""

    def __init__(self):
        super().__init__(timeout=300)

    @discord.ui.button(label="Przelew", emoji="🏦", style=discord.ButtonStyle.primary)
    async def przelew(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(PurchaseModal("🏦 Przelew"))

    @discord.ui.button(label="PSC (Paysafecard)", emoji="💳", style=discord.ButtonStyle.success)
    async def psc(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(PurchaseModal("💳 PSC (Paysafecard)"))


class PurchaseModal(discord.ui.Modal):
    def __init__(self, payment: str):
        super().__init__(title="Zakup moda")
        self.payment = payment
        self.nick = discord.ui.TextInput(label="Twój nick w grze", placeholder="Np. Steve123",
                                         min_length=2, max_length=32)
        self.add_item(self.nick)

    async def on_submit(self, interaction: discord.Interaction):
        await create_ticket(interaction, "zakup-moda",
                            {"👤 Nick": self.nick.value, "💳 Forma płatności": self.payment})


class CloseTicket(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Zamknij ticket", emoji="🔒", style=discord.ButtonStyle.danger,
                       custom_id="ticket:close")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        ch = interaction.channel
        owner_id = (ch.topic or "").split("owner:")[-1].split()[0] if "owner:" in (ch.topic or "") else None
        is_owner = owner_id == str(interaction.user.id)
        if not (is_owner or interaction.user.guild_permissions.manage_channels):
            await interaction.response.send_message("Nie możesz zamknąć tego ticketu.", ephemeral=True)
            return
        await interaction.response.send_message("🔒 Ticket zostanie usunięty za 5 sekund...")
        await asyncio.sleep(5)
        await ch.delete(reason=f"Ticket zamknięty przez {interaction.user}")


def find_open_ticket(guild: discord.Guild, user: discord.abc.User, key: str):
    category = discord.utils.get(guild.categories, name=TICKET_CATEGORY)
    if category is None:
        return None
    for ch in category.text_channels:
        if ch.topic and f"owner:{user.id}" in ch.topic and f"type:{key}" in ch.topic:
            return ch
    return None


async def create_ticket(interaction: discord.Interaction, key: str, fields: dict[str, str]):
    guild = interaction.guild
    user = interaction.user
    label, emoji, _ = TICKET_TYPES[key]

    existing = find_open_ticket(guild, user, key)
    if existing:
        await interaction.response.send_message(f"Masz już otwarty ticket: {existing.mention}", ephemeral=True)
        return

    category = discord.utils.get(guild.categories, name=TICKET_CATEGORY)
    if category is None:
        category = await guild.create_category(TICKET_CATEGORY, overwrites={
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True),
        })

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        user: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                          attach_files=True, read_message_history=True,
                                          embed_links=False),   # bez gifów z Tenora/Giphy
    }
    support = discord.utils.get(guild.roles, name=SUPPORT_ROLE) if SUPPORT_ROLE else None
    if support:
        overwrites[support] = discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                          read_message_history=True)

    safe_name = "".join(c for c in user.name.lower() if c.isalnum() or c in "-_")[:20] or "user"
    ch = await guild.create_text_channel(
        f"{key}-{safe_name}", category=category, overwrites=overwrites,
        topic=f"{emoji} {label} | owner:{user.id} type:{key}",
    )

    embed = discord.Embed(
        title=f"{emoji} {label}",
        description=f"Zgłoszenie od {user.mention}. Ktoś z obsługi wkrótce odpisze.\n"
                    f"Gdy sprawa będzie załatwiona, kliknij **Zamknij ticket**.",
        color=discord.Color.blurple(),
    )
    for name, value in fields.items():
        embed.add_field(name=name, value=value, inline=False)
    ping = support.mention if support else ""
    await ch.send(content=f"{user.mention} {ping}".strip(), embed=embed, view=CloseTicket())
    await interaction.response.send_message(f"✅ Utworzono ticket: {ch.mention}", ephemeral=True)


# --- KANAŁY TYLKO DO CZYTANIA (pisze tylko właściciel) -----------------------
READONLY_CHANNELS = [
    os.getenv("RULES_CHANNEL", "📜・regulamin"),
    os.getenv("NEWS_CHANNEL", "📢・ogłoszenia"),
    os.getenv("CONTEST_CHANNEL", "🎉・konkursy"),
]
INFO_CATEGORY = os.getenv("INFO_CATEGORY", "📌 STREFA INFORMACJI")
HELP_CATEGORY = os.getenv("HELP_CATEGORY", "🆘 STREFA POMOCY")
TEXT_CATEGORY = os.getenv("TEXT_CATEGORY", "💬 TEKSTOWE")
CHAT_CHANNEL = os.getenv("CHAT_CHANNEL", "💬・czat")
TRADE_CHANNEL = os.getenv("TRADE_CHANNEL", "💰・sprzedam-kupię")
SUGGEST_CHANNEL = os.getenv("SUGGEST_CHANNEL", "💡・sugestie")
# kanały, na których każdy może pisać (nazwa -> temat kanału)
OPEN_CHANNELS = {
    CHAT_CHANNEL: "Pogadaj z innymi 💬",
    TRADE_CHANNEL: "Ogłoszenia: sprzedam / kupię / zamienię 💰",
    SUGGEST_CHANNEL: "Napisz, co warto dodać do Auto Rynku 💡",
    os.getenv("TYRKA_CHANNEL", "⛏️・tyrka"): "Pochwal się swoją tyrką ⛏️",
    os.getenv("MEMES_CHANNEL", "😂・memy"): "Wrzucaj memy 😂",
    os.getenv("TIKTOK_CHANNEL", "🎵・tiktoki"): "Tiktoki od administracji 🎵",
}
TIKTOK_CHANNEL = os.getenv("TIKTOK_CHANNEL", "🎵・tiktoki")


async def setup_tiktok_channel(guild: discord.Guild):
    """Tiktoki: widzą wszyscy zweryfikowani, piszą tylko Chat-Mod i admini."""
    ch = discord.utils.get(guild.text_channels, name=TIKTOK_CHANNEL)
    ver = discord.utils.get(guild.roles, name=VERIFY_ROLE)
    if ch is None or ver is None:
        return
    write = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                                        attach_files=True, embed_links=True)
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        ver: discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True,
                                         add_reactions=True, create_public_threads=False,
                                         create_private_threads=False, send_messages_in_threads=False),
        guild.me: write,
    }
    for name in (MOD_ROLE, ADMIN_ROLE):
        role = discord.utils.get(guild.roles, name=name)
        if role:
            overwrites[role] = write
    if ch.overwrites != overwrites:
        try:
            await ch.edit(overwrites=overwrites, topic=OPEN_CHANNELS[TIKTOK_CHANNEL],
                          reason="Tiktoki: piszą tylko Chat-Mod i admini")
            print(f"[{guild.name}] Ustawiono uprawnienia #{TIKTOK_CHANNEL}")
        except discord.HTTPException as e:
            print(f"[{guild.name}] Nie mogę ustawić uprawnień #{TIKTOK_CHANNEL}: {e}")


async def setup_categories(guild: discord.Guild):
    """Kategorie na górze serwera (w tej kolejności) i kanały w nich."""
    layout = [
        (INFO_CATEGORY, [VERIFY_CHANNEL, CHANNEL_NAME, *READONLY_CHANNELS]),
        (HELP_CATEGORY, [TICKET_PANEL_CHANNEL]),
        (TEXT_CATEGORY, list(OPEN_CHANNELS)),
        (CLIENT_CATEGORY, [PRICE_CHANNEL, CONFIG_PRICE_CHANNEL, PAYMENT_CHANNEL, INVITES_CHANNEL, SCAN_CHANNEL, LEGIT_CHANNEL, PROOFS_CHANNEL]),
        (KOSMO_CATEGORY, list(KOSMO_CHANNELS)),
        (VOICE_CATEGORY, []),
    ]
    try:
        ours = []
        for cat_name, channels in layout:
            cat = discord.utils.get(guild.categories, name=cat_name)
            if cat is None:
                cat = await guild.create_category(cat_name)
                print(f"[{guild.name}] Utworzono kategorię {cat_name}")
            ours.append(cat)
            for name in channels:
                ch = discord.utils.get(guild.text_channels, name=name)
                if ch is None and name in OPEN_CHANNELS:
                    # zwykły kanał – każdy może pisać (uprawnienia z kategorii)
                    ch = await guild.create_text_channel(name, category=cat, topic=OPEN_CHANNELS[name])
                    print(f"[{guild.name}] Utworzono kanał #{name}")
                if ch and ch.category_id != cat.id:
                    # sync_permissions=False – kanał zachowuje swoje uprawnienia (np. tylko do czytania)
                    await ch.edit(category=cat, sync_permissions=False)
                    print(f"[{guild.name}] Przeniesiono #{name} do {cat_name}")

            # kolejność kanałów w kategorii: jak w layoucie, reszta pod nimi
            in_cat = sorted(cat.text_channels, key=lambda c: c.position)
            listed = [c for n in channels for c in in_cat if c.name == n]
            wanted_ch = listed + [c for c in in_cat if c not in listed]
            if in_cat != wanted_ch:
                base = min(c.position for c in in_cat)
                await guild._state.http.bulk_channel_update(
                    guild.id, [{"id": c.id, "position": base + i} for i, c in enumerate(wanted_ch)],
                    reason="Kolejność kanałów")
                print(f"[{guild.name}] Ustawiono kolejność kanałów w {cat_name}")

        # kolejność: nasze kategorie na górze, reszta pod nimi (jednym żądaniem)
        others = [c for c in sorted(guild.categories, key=lambda c: c.position) if c not in ours]
        wanted = ours + others
        current = sorted(guild.categories, key=lambda c: c.position)
        if current != wanted:
            await guild._state.http.bulk_channel_update(
                guild.id, [{"id": c.id, "position": i} for i, c in enumerate(wanted)],
                reason="Kolejność kategorii")
            print(f"[{guild.name}] Ustawiono kolejność kategorii")
    except discord.Forbidden:
        print(f"[{guild.name}] Nie mogę ustawić kategorii (brak 'Zarządzanie kanałami').")


async def setup_readonly_channels(guild: discord.Guild):
    """Wszyscy widzą, nikt poza właścicielem serwera (i adminami) nie może pisać."""
    for name in READONLY_CHANNELS:
        if discord.utils.get(guild.text_channels, name=name):
            continue
        try:
            await guild.create_text_channel(name, overwrites={
                guild.default_role: discord.PermissionOverwrite(
                    view_channel=True, send_messages=False, add_reactions=True,
                    create_public_threads=False, create_private_threads=False,
                    send_messages_in_threads=False),
                guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
            })
            print(f"[{guild.name}] Utworzono kanał #{name}")
        except discord.Forbidden:
            print(f"[{guild.name}] Nie mogę utworzyć kanału #{name} (brak 'Zarządzanie kanałami').")


RULES_TEXT = """Wchodząc na serwer, akceptujesz regulamin. **Każdy ma obowiązek go przestrzegać** – niewiedza nie zwalnia z odpowiedzialności.

**§1 Zasady ogólne**
1.1 Zakaz wyzywania, obrażania i poniżania innych.
1.2 Zakaz rasizmu, homofobii, seksizmu i mowy nienawiści.
1.3 Zakaz reklamowania innych serwerów bez zgody administracji.
1.4 Należy zachowywać kulturę osobistą i szanować innych.

**§2 Czat**
2.1 Zakaz spamu i floodu.
2.2 Pisz na kanałach zgodnych z tematem.
2.3 Zakaz nadmiernego oznaczania (@) innych osób i administracji.

**§3 Bezpieczeństwo**
3.1 Zakaz udostępniania cudzych danych osobowych.
3.2 Zakaz wysyłania podejrzanych linków, wirusów i scamów.

**§4 Zakupy**
4.1 Przed zakupem należy dokładnie zapoznać się z ofertą.
4.2 Zakaz oszukiwania administracji oraz wyłudzania produktów.
4.3 W przypadku problemów z zakupem należy skontaktować się z administracją.

✅ Kliknij reakcję poniżej, jeśli akceptujesz regulamin.

*Regulamin może się zmienić. O zmianach poinformujemy na serwerze.*"""


async def setup_rules(guild: discord.Guild):
    """Wysyła regulamin na kanał regulaminu (tylko raz)."""
    ch = discord.utils.get(guild.text_channels, name=READONLY_CHANNELS[0])
    if ch is None:
        return
    embed = discord.Embed(title="📜 REGULAMIN SERWERA", description=RULES_TEXT,
                          color=discord.Color.gold())
    async for msg in ch.history(limit=20):
        if msg.author == guild.me and msg.embeds and "REGULAMIN" in (msg.embeds[0].title or ""):
            # już wysłany – jeśli treść się zmieniła, popraw wiadomość
            if msg.embeds[0].description != RULES_TEXT:
                await msg.edit(embed=embed)
                print(f"[{guild.name}] Zaktualizowano regulamin na #{ch.name}")
            return
    try:
        msg = await ch.send(embed=embed)
        await msg.add_reaction("✅")
        print(f"[{guild.name}] Wysłano regulamin na #{ch.name}")
    except discord.Forbidden:
        print(f"[{guild.name}] Nie mogę pisać na #{ch.name}.")


async def setup_ticket_panel(guild: discord.Guild):
    ch = discord.utils.get(guild.text_channels, name=TICKET_PANEL_CHANNEL)
    if ch is None:
        try:
            ch = await guild.create_text_channel(TICKET_PANEL_CHANNEL, overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=True, send_messages=False),
                guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True),
            }, topic="Kliknij przycisk, żeby otworzyć ticket 🎫")
            print(f"[{guild.name}] Utworzono kanał #{TICKET_PANEL_CHANNEL}")
        except discord.Forbidden:
            print(f"[{guild.name}] Nie mogę utworzyć kanału ticketów (brak 'Zarządzanie kanałami').")
            return
    # nie wysyłaj panelu drugi raz, jeśli już jest
    async for msg in ch.history(limit=20):
        if msg.author == guild.me and msg.components:
            return
    embed = discord.Embed(
        title="🎫 Stwórz ticket",
        description="Wybierz, w czym potrzebujesz pomocy:\n\n"
                    "❓ **Pomoc** – ogólne pytania\n"
                    "🛠️ **Pomoc z modem** – problemy z modem\n"
                    "💰 **Zakup moda** – chcesz kupić moda",
        color=discord.Color.blurple(),
    )
    await ch.send(embed=embed, view=TicketPanel())


views_added = False


@client.event
async def on_ready():
    global views_added
    if not views_added:
        client.add_view(TicketPanel())
        client.add_view(CloseTicket())
        client.add_view(VerifyPanel())
        views_added = True
        asyncio.get_running_loop().create_task(keep_alive())
    print(f"Zalogowano jako {client.user}")
    for guild in client.guilds:
        await restore_invite_map(guild)
        invite_cache[guild.id] = await snapshot_invites(guild)
        vanity_cache[guild.id] = await get_vanity_uses(guild)
        await get_welcome_channel(guild)
        await get_join_role(guild)
        await give_role_to_everyone(guild)
        await setup_kosmo_channel(guild)
        await setup_client_zone(guild)
        # cenniki są teraz wysyłane ręcznie (webhook) – bot ich nie dosyła
        # await setup_price_message(guild)
        await setup_price_message(guild, info_messages(guild))
        await setup_mod_role(guild)
        await setup_admin_role(guild)
        await setup_voice(guild)
        await block_gifs_in_open_tickets(guild)
        try:
            tree.copy_global_to(guild=guild)
            await tree.sync(guild=guild)
        except discord.HTTPException as e:
            print(f"[{guild.name}] Nie udało się dodać komend /kosmo: {e}")
        await setup_ticket_panel(guild)
        await setup_readonly_channels(guild)
        await setup_rules(guild)
        await setup_verification(guild)
        await setup_categories(guild)
        await setup_tiktok_channel(guild)
        try:
            for inv in await guild.invites():
                await fix_hidden_invite(guild, inv)
        except discord.HTTPException as e:
            print(f"[{guild.name}] Nie mogę sprawdzić zaproszeń: {e}")


@client.event
async def on_guild_join(guild: discord.Guild):
    invite_cache[guild.id] = await snapshot_invites(guild)
    vanity_cache[guild.id] = await get_vanity_uses(guild)
    await get_welcome_channel(guild)


@client.event
async def on_invite_create(invite: discord.Invite):
    invite_cache.setdefault(invite.guild.id, {})[invite.code] = (invite.uses or 0, invite.inviter)
    guild = client.get_guild(invite.guild.id)
    if guild:
        await fix_hidden_invite(guild, invite)


@client.event
async def on_invite_delete(invite: discord.Invite):
    # nie usuwamy od razu – zaproszenie jednorazowe znika w momencie wejścia,
    # a potrzebujemy go do sprawdzenia, kto zaprosił (porządek robi on_member_join)
    pass


@client.event
async def on_member_join(member: discord.Member):
    guild = member.guild
    await give_join_role(member)
    old = invite_cache.get(guild.id, {})
    new = await snapshot_invites(guild)

    used_code, inviter = None, None
    # 1) zaproszenie, którego licznik wzrósł
    for code, (uses, who) in new.items():
        if uses > old.get(code, (0, None))[0]:
            used_code, inviter = code, who
            break
    # 2) zaproszenie, które zniknęło (np. limit użyć = 1)
    if used_code is None:
        gone = [c for c in old if c not in new]
        if len(gone) == 1:
            used_code, inviter = gone[0], old[gone[0]][1]
    # 3) własny link serwera (vanity)
    vanity_now = await get_vanity_uses(guild)
    if used_code is None and vanity_now is not None and vanity_now > (vanity_cache.get(guild.id) or 0):
        used_code = "vanity"
    vanity_cache[guild.id] = vanity_now
    invite_cache[guild.id] = new

    channel = await get_welcome_channel(guild)
    if channel is None:
        return
    join_no = people_count(guild)

    embed = discord.Embed(
        title="👋 Nowa osoba na serwerze!",
        description=f"Witaj {member.mention} na **{guild.name}**!",
        color=discord.Color.green(),
    )
    # obrazek: rakieta lądująca na księżycu + awatar na środku
    file = None
    try:
        avatar_bytes = await member.display_avatar.replace(format="png", size=256).read()
        img = await asyncio.to_thread(make_welcome_image, avatar_bytes, member.display_name,
                                      join_no, member.id)
        file = discord.File(img, filename="powitanie.png")
        embed.set_image(url="attachment://powitanie.png")
    except Exception as e:
        print(f"[{guild.name}] Nie udało się zrobić obrazka powitalnego: {e}")
        embed.set_thumbnail(url=member.display_avatar.url)

    if inviter:
        total = sum(u for (u, who) in new.values() if who and who.id == inviter.id) + carried_uses(inviter.id)
        embed.add_field(name="Zaprosił(a)", value=f"{inviter.mention}\n(ma już **{total}** zaproszeń)", inline=True)
    elif used_code == "vanity":
        embed.add_field(name="Zaprosił(a)", value="własny link serwera", inline=True)
    else:
        embed.add_field(name="Zaprosił(a)", value="nie udało się ustalić", inline=True)

    embed.set_footer(text=f"Jesteś {join_no}. osobą na serwerze")
    if file:
        await channel.send(embed=embed, file=file)
    else:
        await channel.send(embed=embed)


@client.event
async def on_member_remove(member: discord.Member):
    """Ktoś wyszedł – kasujemy jego powitanie, żeby numeracja w powitalni się zgadzała."""
    if member.bot:
        return
    channel = await get_welcome_channel(member.guild)
    if channel is None:
        return
    try:
        async for msg in channel.history(limit=500):
            if msg.author == member.guild.me and any(
                    member.mention in (e.description or "") for e in msg.embeds):
                await msg.delete()
                print(f"[{member.guild.name}] Usunięto powitanie {member} (wyszedł z serwera)")
    except discord.HTTPException as e:
        print(f"[{member.guild.name}] Nie mogę usunąć powitania {member}: {e}")


# --- BLOKADA GIFÓW W TICKETACH -----------------------------------------------------
GIF_MARKERS = ("tenor.com", "giphy.com", ".gif")


async def block_gifs_in_open_tickets(guild: discord.Guild):
    """Otwarte tickety: graczom wyłączamy osadzanie linków (przycisk GIF znika)."""
    cat = discord.utils.get(guild.categories, name=TICKET_CATEGORY)
    if cat is None:
        return
    for ch in cat.text_channels:
        for target, ow in ch.overwrites.items():
            if isinstance(target, discord.Member) and not target.bot and ow.embed_links is not False:
                ow.embed_links = False
                try:
                    await ch.set_permissions(target, overwrite=ow, reason="Blokada gifów")
                except discord.HTTPException:
                    pass


@client.event
async def on_message(message: discord.Message):
    # usuwa gify w ticketach (działa, gdy włączony Message Content Intent)
    if (message.author.bot or message.guild is None or not isinstance(message.author, discord.Member)
            or message.channel.category is None or message.channel.category.name != TICKET_CATEGORY
            or message.author.guild_permissions.manage_messages):
        return
    has_gif = any((a.filename or "").lower().endswith(".gif") or a.content_type == "image/gif"
                  for a in message.attachments)
    has_gif = has_gif or any(m in message.content.lower() for m in GIF_MARKERS)
    if not has_gif:
        return
    try:
        await message.delete()
        await message.channel.send(f"{message.author.mention} ❌ W ticketach nie można wysyłać gifów.",
                                   delete_after=5)
    except discord.HTTPException:
        pass


# --- WŁASNE KANAŁY GŁOSOWE ----------------------------------------------------
# Wejdź na kanał "➕ ..." – bot zrobi Ci własny kanał z limitem osób i Cię przeniesie.
# Gdy wszyscy wyjdą, kanał sam się usuwa. Właściciel kanału może zmienić nazwę i limit.
VOICE_CATEGORY = os.getenv("VOICE_CATEGORY", "🔊 GŁOSOWE")
VOICE_CREATORS = {          # nazwa kanału-tworzącego -> limit osób (0 = bez limitu)
    "➕ Stwórz kanał • max 2": 2,
    "➕ Stwórz kanał • max 3": 3,
    "➕ Stwórz kanał • max 5": 5,
    "➕ Stwórz kanał • bez limitu": 0,
}
TEMP_VOICE_PREFIX = "🔊・"


def is_temp_voice(ch) -> bool:
    return (isinstance(ch, discord.VoiceChannel) and ch.category is not None
            and ch.category.name == VOICE_CATEGORY and ch.name.startswith(TEMP_VOICE_PREFIX))


async def setup_voice(guild: discord.Guild):
    try:
        cat = discord.utils.get(guild.categories, name=VOICE_CATEGORY)
        if cat is None:
            cat = await guild.create_category(VOICE_CATEGORY)
            print(f"[{guild.name}] Utworzono kategorię {VOICE_CATEGORY}")
        for name in VOICE_CREATORS:
            if discord.utils.get(cat.voice_channels, name=name) is None:
                await guild.create_voice_channel(name, category=cat)
                print(f"[{guild.name}] Utworzono kanał głosowy {name}")
        # sprzątanie pustych kanałów po restarcie
        for ch in cat.voice_channels:
            if is_temp_voice(ch) and not ch.members:
                await ch.delete(reason="Pusty kanał głosowy")
    except discord.Forbidden:
        print(f"[{guild.name}] Nie mogę ustawić kanałów głosowych (brak 'Zarządzanie kanałami').")


@client.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    new = after.channel
    if (new and new.category and new.category.name == VOICE_CATEGORY
            and new.name in VOICE_CREATORS and not member.bot):
        limit = VOICE_CREATORS[new.name]
        try:
            ch = await member.guild.create_voice_channel(
                f"{TEMP_VOICE_PREFIX}{member.display_name}"[:100],
                category=new.category, user_limit=limit,
                overwrites={**new.category.overwrites,
                            member: discord.PermissionOverwrite(connect=True, manage_channels=True,
                                                                move_members=True)},
                reason=f"Własny kanał {member}")
            await member.move_to(ch)
        except discord.HTTPException as e:
            print(f"[{member.guild.name}] Nie mogę zrobić kanału głosowego: {e}")

    old = before.channel
    if old and old != new and is_temp_voice(old) and not old.members:
        try:
            await old.delete(reason="Pusty kanał głosowy")
        except discord.HTTPException:
            pass


if not TOKEN:
    raise SystemExit("Brak DISCORD_TOKEN – wpisz go do pliku .env (patrz .env.example).")
client.run(TOKEN)
