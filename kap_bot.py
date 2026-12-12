import json
import os
from pathlib import Path
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

SEEN_FILE = Path("seen_ids.json")
KAP_URLS = [
    "https://www.kap.org.tr/tr",
    "https://www.kap.org.tr/tr/bildirim-sorgu",
    "https://www.kap.org.tr/tr/BildirimDetay",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}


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


def fetch_disclosures() -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen_in_run: set[str] = set()
    any_success = False

    for base_url in KAP_URLS:
        try:
            resp = requests.get(base_url, headers=HEADERS, timeout=25)
            print(f"{base_url} -> HTTP {resp.status_code}, boyut: {len(resp.text)} karakter")
            resp.raise_for_status()
            any_success = True
        except requests.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else "?"
            print(f"{base_url} -> HTTP hatasi: {code}")
            continue

        soup = BeautifulSoup(resp.text, "html.parser")
        all_links = soup.find_all("a", href=True)
        print(f"{base_url} icindeki toplam <a> etiketi: {len(all_links)}")

        for link in all_links:
            raw_href = link["href"].strip()
            href_lower = raw_href.lower()

            if not any(k in href_lower for k in ("bildirim", "disclosure", "bist", "sirket")):
                continue

            full_url = urljoin(base_url, raw_href)
            disclosure_id = full_url.rstrip("/").split("/")[-1].split("?")[0]
            if not disclosure_id or disclosure_id in seen_in_run:
                continue

            title = " ".join(link.get_text(" ", strip=True).split())
            if len(title) < 4:
                continue

            seen_in_run.add(disclosure_id)
            items.append({
                "id": disclosure_id,
                "title": title,
                "url": full_url,
            })

    if not any_success:
        raise RuntimeError("Gecerli bir KAP sayfa adresi yanit vermedi.")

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
    print(f"Bulunan kayit sayisi: {len(disclosures)}")

    new_items = [item for item in disclosures if item["id"] not in seen_ids]

    if first_run:
        for item in disclosures:
            seen_ids.add(item["id"])
        save_seen_ids(seen_ids)
        print(f"Ilk calistirma: {len(seen_ids)} kayit seen_ids.json dosyasina eklendi.")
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
