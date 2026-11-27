#!/usr/bin/env python3
"""
TikTok Comment Likes Drip-Feed Sender (GodOfPanel API v2)
Automatski šalje inicijalni udar lajkova odmah, a ostatak u tempiranim talasima
kako bi komentar zadržao velocity/momentum i ostao na vrhu.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

# ==========================================
# KONFIGURACIJA PANELA
# ==========================================
PANEL_URL = "https://godofpanel.com/api/v2"
API_KEY = "ff9e106148468ef7b5639e9b46e2d2f4"
SERVICE_ID = 8771
MIN_LIKES = 50

# Optimalni profili (procenat ukupnih lajkova, pauza u minutama PRIJE tog talasa)
# "momentum" (preporučeno): 55% odmah -> 15% (+30m) -> 10% (+45m) -> 10% (+45m) -> 10% (+60m)
# "70_5": 70% odmah -> 6x po 5% svakih 45 min
PROFILES = {
    "momentum": [
        (0.55, 0),
        (0.15, 30),
        (0.10, 45),
        (0.10, 45),
        (0.10, 60),
    ],
    "70_5": [
        (0.70, 0),
        (0.05, 45),
        (0.05, 45),
        (0.05, 45),
        (0.05, 45),
        (0.05, 45),
        (0.05, 45),
    ],
}


def api_request(payload: dict, retries: int = 3) -> dict:
    """Šalje POST zahtjev na PerfectPanel API v2 sa automatskim retry-jem."""
    data = urllib.parse.urlencode({"key": API_KEY, **payload}).encode("utf-8")
    req = urllib.request.Request(
        PANEL_URL,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "Mozilla/5.0 (DripLikesBot/1.0)",
        },
        method="POST",
    )

    last_err = None
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as e:
            last_err = e
            if attempt < retries:
                time.sleep(3 * attempt)
    raise RuntimeError(f"API greška nakon {retries} pokušaja: {last_err}")


def get_balance() -> str:
    """Provjerava trenutni balans na panelu."""
    res = api_request({"action": "balance"})
    if "balance" in res:
        currency = res.get("currency", "USD")
        return f"{res['balance']} {currency}"
    return f"Nepoznato ({res})"


def send_comment_likes(link: str, username: str, quantity: int) -> dict:
    """Šalje jednu narudžbu za lajkove na komentar."""
    return api_request({
        "action": "add",
        "service": SERVICE_ID,
        "link": link,
        "username": username,
        "quantity": quantity,
    })


def build_schedule(total_likes: int, profile_name: str = "momentum", min_qty: int = MIN_LIKES) -> list[tuple[int, int]]:
    """
    Pravi raspored talasa [(kolicina, cekanje_u_minutama), ...] tako da:
    1) Svaki talas ima >= min_qty (50) lajkova.
    2) Zbir svih talasa je tačno jednak total_likes.
    """
    if total_likes < min_qty:
        raise ValueError(f"Ukupan broj lajkova ({total_likes}) ne može biti manji od minimuma ({min_qty}).")

    # Ako nije moguće podijeliti ni na 2 talasa od po >= 50, šalji sve odmah
    if total_likes < min_qty * 2:
        return [(total_likes, 0)]

    template = PROFILES[profile_name]

    # Maksimalan broj talasa koje možemo imati a da prvi bude bar pola, a ostali >= min_qty
    waves = []
    remaining = total_likes

    for idx, (pct, delay_min) in enumerate(template):
        if idx == 0:
            qty = max(min_qty, round(total_likes * pct))
            # Ostavi bar dovoljno za još jedan talas ako je ukupno >= 2*min_qty
            if total_likes - qty < min_qty and total_likes >= min_qty * 2:
                qty = total_likes - min_qty
            waves.append([qty, delay_min])
            remaining -= qty
        else:
            qty = round(total_likes * pct)
            waves.append([qty, delay_min])
            remaining -= qty

    # Koriguj eventualnu razliku zbog zaokruživanja na prvi talas
    if remaining != 0:
        waves[0][0] += remaining

    # Spoji sve naknadne talase koji su pali ispod min_qty (50)
    merged = [waves[0]]
    buffer_qty = 0
    buffer_delay = 0

    for qty, delay_min in waves[1:]:
        buffer_qty += qty
        buffer_delay += delay_min
        if buffer_qty >= min_qty:
            merged.append([buffer_qty, buffer_delay])
            buffer_qty = 0
            buffer_delay = 0

    # Ako je ostalo manje od min_qty na kraju, dodaj zadnjem talasu
    if buffer_qty > 0:
        merged[-1][0] += buffer_qty

    return [(q, d) for q, d in merged]


def format_eta(minutes_from_now: int) -> str:
    return (datetime.now() + timedelta(minutes=minutes_from_now)).strftime("%H:%M:%S")


def run_drip(link: str, username: str, total_likes: int, profile_name: str, dry_run: bool) -> None:
    clean_link = link.strip()
    clean_user = username.strip().lstrip("@")
    schedule = build_schedule(total_likes, profile_name=profile_name)

    print("\n" + "=" * 56)
    print(f"  TikTok Comment Likes Drip-Feed | Service #{SERVICE_ID}")
    print("=" * 56)
    print(f"  Link:     {clean_link}")
    print(f"  Username: @{clean_user}")
    print(f"  Ukupno:   {total_likes} lajkova ({len(schedule)} talasa)")
    print(f"  Profil:   {profile_name}")
    print(f"  Mod:      {'DRY-RUN (test bez slanja)' if dry_run else 'LIVE (šalje na panel)'}")

    if not dry_run:
        try:
            print(f"  Balans:   {get_balance()}")
        except Exception as e:
            print(f"  Balans:   Greška pri provjeri ({e})")

    print("-" * 56)
    print("  Planirani raspored:")
    cumulative_min = 0
    for i, (qty, delay_min) in enumerate(schedule, start=1):
        cumulative_min += delay_min
        when = "ODMAH" if delay_min == 0 else f"+{cumulative_min} min ({format_eta(cumulative_min)})"
        print(f"   Talas {i}: {qty:>4} lajkova  |  {when}")
    print("=" * 56 + "\n")

    orders = []
    for i, (qty, delay_min) in enumerate(schedule, start=1):
        if delay_min > 0:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Čekam {delay_min} min do talasa {i}/{len(schedule)} ({qty} lajkova)...")
            if not dry_run:
                time.sleep(delay_min * 60)

        now_str = datetime.now().strftime("%H:%M:%S")
        if dry_run:
            print(f"[{now_str}] [DRY-RUN] Talas {i}/{len(schedule)}: poslao bih {qty} lajkova za @{clean_user}")
            orders.append({"wave": i, "quantity": qty, "order": "DRY_RUN"})
            continue

        try:
            resp = send_comment_likes(clean_link, clean_user, qty)
            if "order" in resp:
                order_id = resp["order"]
                print(f"[{now_str}] [OK] Talas {i}/{len(schedule)}: poslano {qty} lajkova | Order ID: #{order_id}")
                orders.append({"wave": i, "quantity": qty, "order": order_id})
            else:
                print(f"[{now_str}] [GREŠKA] Talas {i}/{len(schedule)} ({qty} lajkova): {resp}")
                orders.append({"wave": i, "quantity": qty, "error": resp})
        except Exception as e:
            print(f"[{now_str}] [GREŠKA] Talas {i}/{len(schedule)} ({qty} lajkova): {e}")
            orders.append({"wave": i, "quantity": qty, "error": str(e)})

    print("\n" + "=" * 56)
    print("  ZAVRŠENO! Sažetak narudžbi:")
    for item in orders:
        if "order" in item:
            print(f"   - Talas {item['wave']}: {item['quantity']} lajkova -> Order #{item['order']}")
        else:
            print(f"   - Talas {item['wave']}: {item['quantity']} lajkova -> NEUSPJEŠNO ({item['error']})")
    print("=" * 56 + "\n")


def main():
    parser = argparse.ArgumentParser(description="GodOfPanel TikTok Comment Likes Drip-Feed")
    parser.add_argument("--link", help="TikTok link videa")
    parser.add_argument("--username", help="Username komentara (sa ili bez @)")
    parser.add_argument("--total", type=int, help=f"Ukupan broj lajkova (min {MIN_LIKES})")
    parser.add_argument(
        "--profile",
        choices=list(PROFILES.keys()),
        default="momentum",
        help="Krivulja slanja: 'momentum' (55/15/10/10/10) ili '70_5' (70 + 6x5)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Testni mod bez slanja pravih narudžbi")
    args = parser.parse_args()

    link = args.link or input("Unesi TikTok link videa: ").strip()
    username = args.username or input("Unesi username komentara: ").strip()

    if args.total is not None:
        total = args.total
    else:
        while True:
            raw_total = input(f"Unesi ukupan broj lajkova (min {MIN_LIKES}): ").strip()
            if raw_total.isdigit() and int(raw_total) >= MIN_LIKES:
                total = int(raw_total)
                break
            print(f"Greška: Unesi cijeli broj >= {MIN_LIKES}.")

    run_drip(link=link, username=username, total_likes=total, profile_name=args.profile, dry_run=args.dry_run)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nPrekinuto od strane korisnika.")
        sys.exit(0)
