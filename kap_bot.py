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
    trimmed = sorted(seen_ids)[-2000:]
    SEEN_FILE.write_text(
        json.dumps(trimmed, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def extract_disclosure_id(href: str) -> str | None:
    match = ID_PATTERN.search(href)
    if match:
        return match.group(1)

    if any(k in href.lower() for k in ("bildirim", "disclosure")):
        fallback = FALLBACK_NUM_PATTERN.search(href)
        if fallback:
            return fallback.group(1)

    return None


def fetch_html_with_playwright(url: str) -> str:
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
        page.goto(url, wait_until="networkidle", timeout=45000)
        page.wait_for_timeout(4000)
        html = page.content()
        browser.close()
        return html


def fetch_disclosures() -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen_in_run: set[str] = set()
    any_success = False

    for base_url in KAP_URLS:
        try:
            html = fetch_html_with_playwright(base_url)
            any_success = True
            print(f"{base_url} -> yuklendi, boyut: {len(html)} karakter")
        except Exception as exc:
            print(f"{base_url} -> yukleme hatasi: {exc}")
            continue

        soup = BeautifulSoup(html, "html.parser")
        for link in soup.find_all("a", href=True):
            raw_href = link["href"].strip()
            disclosure_id = extract_disclosure_id(raw_href)
            if not disclosure_id or disclosure_id in seen_in_run:
                continue

            title = " ".join(link.get_text(" ", strip=True).split())
            if len(title) < 4:
                title = f"KAP Bildirimi #{disclosure_id}"

            full_url = urljoin(base_url, raw_href)
            seen_in_run.add(disclosure_id)
            items.append({
                "id": disclosure_id,
                "title": title,
                "url": full_url,
            })

    if not any_success:
        raise RuntimeError("Gecerli bir KAP sayfa adresi yuklenemedi.")

    return items


def send_telegram_message(token: str, chat_id: str, text: str) -> None:
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text[:4096],
        "disable_web_page_preview": False,
    }
    resp = requests.post(api_url, json=payload, timeout=20)
    resp.raise_for_status()


def main() -> None:
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError("TELEGRAM_TOKEN veya TELEGRAM_CHAT_ID ortam degiskeni eksik.")

    seen_ids = load_seen_ids()
    first_run = len(seen_ids) == 0
    disclosures = fetch_disclosures()
    print(f"Bulunan bildirim sayisi: {len(disclosures)}")

    new_items = [item for item in disclosures if item["id"] not in seen_ids]

    if first_run:
        for item in disclosures:
            seen_ids.add(item["id"])
        save_seen_ids(seen_ids)
        print(f"Ilk calistirma: {len(seen_ids)} bildirim kaydedildi.")
        return

    sent_count = 0
    for item in reversed(new_items):
        msg = f"Yeni KAP Bildirimi\n\n{item['title']}\n{item['url']}"
        send_telegram_message(token, chat_id, msg)
        seen_ids.add(item["id"])
        sent_count += 1

    save_seen_ids(seen_ids)
    print(f"Gonderilen yeni bildirim sayisi: {sent_count}")


if __name__ == "__main__":
    main()
