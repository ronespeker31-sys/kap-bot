import json
import os
import re
from pathlib import Path
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

SEEN_FILE = Path("seen_ids.json")
KAP_URLS = [
    "https://www.kap.org.tr/tr",
    "https://www.kap.org.tr/tr/bildirim-sorgu",
]

ID_PATTERN = re.compile(
    r"(?:/Bildirim/|/BildirimDetay/|/disclosure/)(\d{5,})",
    re.IGNORECASE,
)
FALLBACK_NUM_PATTERN = re.compile(r"/(\d{6,})(?:[/?#]|$)")


def load_seen_ids() -> set[str]:
    if not SEEN_FILE.exists():
        return set()
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {str(item) for item in data}
    except (OSError, json.JSONDecodeError):
        pass
    return set()


def save_seen_ids(seen_ids: set[str]) -> None:
    ordered = sorted(seen_ids, key=lambda x: (len(x), x))
    SEEN_FILE.write_text(
        json.dumps(ordered, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def fetch_rendered_pages(urls: list[str]) -> list[tuple[str, str]]:
    pages_html: list[tuple[str, str]] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            locale="tr-TR",
        )
        page = context.new_page()
        page.set_default_timeout(60000)

        for url in urls:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4000)
                html = page.content()
                print(url + " -> yuklendi, boyut: " + str(len(html)) + " karakter")
                pages_html.append((url, html))
            except Exception as exc:
                print(url + " -> yukleme hatasi: " + str(exc))
                try:
                    partial_html = page.content()
                    if partial_html:
                        pages_html.append((url, partial_html))
                except Exception:
                    pass

        context.close()
        browser.close()
    return pages_html


def extract_disclosures(pages_html: list[tuple[str, str]]) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}

    for base_url, html in pages_html:
        soup = BeautifulSoup(html, "html.parser")
        for a_tag in soup.find_all("a", href=True):
            href = a_tag["href"].strip()
            full_url = urljoin(base_url, href)

            match = ID_PATTERN.search(full_url)
            if not match:
                match = FALLBACK_NUM_PATTERN.search(full_url)
            if not match:
                continue

            disc_id = match.group(1)
            title = " ".join(a_tag.get_text(" ", strip=True).split())
            if disc_id not in found or (title and not found[disc_id]["title"]):
                found[disc_id] = {
                    "id": disc_id,
                    "title": title or ("KAP Bildirimi #" + disc_id),
                    "url": full_url,
                }

    return found


def send_telegram_message(token: str, chat_id: str, text: str) -> bool:
    url = "https://api.telegram.org/bot" + token + "/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": False,
    }
    try:
        resp = requests.post(url, json=payload, timeout=20)
        print("Telegram yaniti [" + str(resp.status_code) + "]: " + resp.text)
        return resp.ok
    except Exception as exc:
        print("Telegram gonderim hatasi: " + str(exc))
        return False


def main() -> None:
    token = os.getenv("TELEGRAM_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    seen_ids = load_seen_ids()
    first_run = len(seen_ids) == 0

    pages_html = fetch_rendered_pages(KAP_URLS)
    disclosures = extract_disclosures(pages_html)
    print("Bulunan bildirim sayisi: " + str(len(disclosures)))

    if not disclosures:
        print("Gonderilen yeni bildirim sayisi: 0")
        return

    if first_run:
        seen_ids.update(disclosures.keys())
        save_seen_ids(seen_ids)
        print("Ilk calistirma: " + str(len(disclosures)) + " bildirimi kaydedildi.")
        return

    new_items = [
        item for disc_id, item in disclosures.items() if disc_id not in seen_ids
    ]
    new_items.sort(key=lambda x: (len(x["id"]), x["id"]))

    sent_count = 0
    for item in new_items:
        msg = (
            "Yeni KAP Bildirimi\n"
            + "No: " + item["id"] + "\n"
            + "Baslik: " + item["title"] + "\n"
            + "Baglanti: " + item["url"]
        )
        if token and chat_id:
            if send_telegram_message(token, chat_id, msg):
                sent_count += 1
                seen_ids.add(item["id"])
        else:
            print("TELEGRAM_TOKEN veya TELEGRAM_CHAT_ID eksik.")
            seen_ids.add(item["id"])

    if new_items:
        save_seen_ids(seen_ids)

    print("Gonderilen yeni bildirim sayisi: " + str(sent_count))


if __name__ == "__main__":
    main()
