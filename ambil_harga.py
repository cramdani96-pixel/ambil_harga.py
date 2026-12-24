#!/usr/bin/env python3
"""Ambil harga emas 1 gram dari beberapa situs, simpan ke harga.json.

Halaman dibuka dengan Chromium (Playwright) karena banyak situs memuat tabel
harga lewat JavaScript. Kalau satu sumber gagal, harga terakhirnya
dipertahankan (status "lama") dan teks halamannya disimpan di folder debug/.
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

OUTPUT = Path("harga.json")
DEBUG = Path("debug")
WIB = timezone(timedelta(hours=7))

# Batas kewajaran harga per gram. Perbarui kalau harga emas bergerak jauh.
MIN_HARGA, MAX_HARGA = 1_000_000, 6_000_000

UANG = re.compile(r"^(?:Rp\.?\s*)?\d{1,3}(?:[.,]\d{3})+$", re.I)
SATU_GRAM = re.compile(r"^1(?:\s*(?:gr|gram))?$", re.I)


def angka(teks):
    return int(re.sub(r"\D", "", teks))


def token(teks):
    """Pecah teks halaman menjadi potongan per baris / per sel tabel."""
    return [t.strip() for t in re.split(r"[\n\t|]+", teks) if t.strip()]


def baris_1gram(teks, mulai, selesai=None, minimal=2):
    """Cari baris berat 1 gram setelah judul `mulai`, kembalikan harga-harganya."""
    daftar = token(teks)
    for i, t in enumerate(daftar):
        if not re.search(mulai, t, re.I):
            continue
        for j in range(i + 1, len(daftar)):
            if selesai and re.search(selesai, daftar[j], re.I):
                break
            if SATU_GRAM.match(daftar[j]):
                harga = []
                for x in daftar[j + 1:]:
                    if UANG.match(x):
                        harga.append(angka(x))
                    elif x == "-":
                        harga.append(None)
                    else:
                        break
                if len(harga) >= minimal:
                    return harga
    raise ValueError(f"baris 1 gram tidak ditemukan setelah '{mulai}'")


def cari(teks, pola):
    m = re.search(pola, teks, re.I)
    if not m:
        raise ValueError(f"pola tidak ditemukan: {pola}")
    return angka(m.group(1))


# ---------- Parser tiap sumber: kembalikan {nama: (jual, buyback)} ----------

def p_galeri24(teks, _tabel):
    hasil = {}
    for kunci, judul in [("galeri24", "GALERI 24"), ("antam_galeri24", "ANTAM"),
                         ("ubs", "UBS"), ("lotus_archi_galeri24", "LOTUS ARCHI")]:
        try:
            h = baris_1gram(teks, rf"^Harga {judul}$", r"^Harga (?!Jual|Buyback)")
            hasil[kunci] = (h[0], h[1])
        except ValueError as e:
            print(f"  peringatan galeri24/{judul}: {e}")
    return hasil


def p_logammulia(teks, _tabel):
    # Kolom: harga dasar, lalu harga + PPh. Yang dipakai harga dasar.
    h = baris_1gram(teks, r"Harga di-update|Harga Dasar|Base Price")
    return {"antam": (h[0], None)}


def p_logammulia_buyback(teks, _tabel):
    return {"antam": (None, cari(teks, r"Harga Buyback[^\d]{0,60}?(\d{1,3}(?:[.,]\d{3})+)"))}


def p_pegadaian(teks, _tabel):
    hasil = {}
    try:
        h = baris_1gram(teks, r"Harga Emas Batangan", minimal=3)  # Galeri24, Antam, UBS
        for kunci, harga in zip(["pegadaian_galeri24", "pegadaian_antam", "pegadaian_ubs"], h):
            if harga:
                hasil[kunci] = (harga, None)
    except ValueError as e:
        print(f"  peringatan pegadaian batangan: {e}")
    try:
        # Tabungan emas ditampilkan per 0,01 gram, jadi dikali 100.
        beli = cari(teks, r"Beli Emas\s*Rp\.?\s*([\d.]+)\s*/\s*0,01")
        jual = cari(teks, r"Jual Emas\s*Rp\.?\s*([\d.]+)\s*/\s*0,01")
        hasil["pegadaian_tabungan"] = (beli * 100, jual * 100)
    except ValueError as e:
        print(f"  peringatan pegadaian tabungan: {e}")
    return hasil


def p_emasku(teks, _tabel):
    h = baris_1gram(teks, r"Harga Dasar")
    return {"emasku": (h[0], h[1])}


def p_waris(teks, _tabel):
    m = re.search(r"Rp\s*([\d.]+)\s*\**\s*Harga Buyback\s*:?\s*Rp\s*([\d.]+)", teks, re.I)
    if not m:
        raise ValueError("harga/buyback Waris tidak ditemukan")
    return {"waris_sampoerna": (angka(m.group(1)), angka(m.group(2)))}


def p_lotus(teks, _tabel):
    jual = cari(teks, r"(?<!BUYBACK )HARGA PER GRAM[\s\S]{0,40}?Rp\.?\s*(\d[\d.]+)")
    beli_kembali = cari(teks, r"BUYBACK PER GRAM[\s\S]{0,40}?Rp\.?\s*(\d[\d.]+)")
    return {"lotus_archi": (jual, beli_kembali)}


def p_semar(_teks, tabel):
    # Ada beberapa kolom buyback, jadi kolom dipilih berdasarkan judulnya.
    for t in tabel:
        for n, judul in enumerate(t):
            kepala = [" ".join(k.split()).upper() for k in judul]
            if "SMG PRESS 24K" not in kepala:
                continue
            i_jual = kepala.index("SMG PRESS 24K")
            i_beli = next((i for i, k in enumerate(kepala)
                           if re.fullmatch(r"BUY ?BACK SMG PRESS 24K", k)), None)
            for baris in t[n + 1:]:
                if baris and SATU_GRAM.match(baris[0].strip()) and len(baris) == len(kepala):
                    beli = angka(baris[i_beli]) if i_beli is not None else None
                    return {"semar_gold": (angka(baris[i_jual]), beli)}
    raise ValueError("tabel SMG PRESS 24K tidak ditemukan")


SUMBER = [
    # (id, url, parser, kunci yang diharapkan)
    ("logammulia", "https://logammulia.com/id/harga-emas-hari-ini", p_logammulia, ["antam"]),
    # URL buyback ini belum diverifikasi. Kalau gagal, buyback Antam berisi null.
    ("logammulia_buyback", "https://logammulia.com/id/sell/gold", p_logammulia_buyback, []),
    ("galeri24", "https://galeri24.co.id/harga-emas", p_galeri24,
     ["galeri24", "antam_galeri24", "ubs", "lotus_archi_galeri24"]),
    ("pegadaian", "https://pegadaian.co.id/harga-emas", p_pegadaian,
     ["pegadaian_galeri24", "pegadaian_antam", "pegadaian_ubs", "pegadaian_tabungan"]),
    ("emasku", "https://hrtagold.id/en/gold-price", p_emasku, ["emasku"]),
    ("waris", "https://sampoernagold.com/product-detail/waris-sampoerna-1-gr", p_waris,
     ["waris_sampoerna"]),
    ("lotus_archi", "https://lotusarchi.com/", p_lotus, ["lotus_archi"]),
    ("semar", "https://semar.co.id/harga-emas-hari-ini/", p_semar, ["semar_gold"]),
]

# Ambil isi semua <table> sebagai daftar baris berisi daftar sel.
JS_TABEL = """() => [...document.querySelectorAll('table')].map(t =>
  [...t.rows].map(r => [...r.cells].map(c => c.innerText.trim())))"""


def buka(browser, url):
    """Buka halaman, kembalikan (teks, tabel) dari semua frame."""
    konteks = browser.new_context(locale="id-ID", timezone_id="Asia/Jakarta")
    try:
        hal = konteks.new_page()
        res = hal.goto(url, wait_until="domcontentloaded", timeout=60_000)
        if res and res.status >= 400:
            raise ValueError(f"HTTP {res.status}")
        try:
            hal.wait_for_load_state("networkidle", timeout=20_000)
        except Exception:
            pass  # sebagian situs tidak pernah benar-benar diam
        hal.wait_for_timeout(3_000)
        teks, tabel = [], []
        for frame in hal.frames:
            try:
                teks.append(frame.inner_text("body", timeout=5_000))
                tabel.extend(frame.evaluate(JS_TABEL))
            except Exception:
                pass
        return "\n".join(teks), tabel
    finally:
        konteks.close()


def wajar(jual, beli):
    for h in (jual, beli):
        if h is not None and not MIN_HARGA <= h <= MAX_HARGA:
            return False
    if jual and beli and not 0.7 * jual <= beli <= jual:
        return False
    return jual is not None or beli is not None


def main(browser):
    try:
        lama = json.loads(OUTPUT.read_text(encoding="utf-8"))["harga"]
    except (OSError, ValueError, KeyError):
        lama = {}
    sekarang = datetime.now(WIB).isoformat(timespec="seconds")
    harga, gagal = {}, []

    for nama, url, parser, diharapkan in SUMBER:
        print(f"{nama}: {url}")
        teks, hasil = "", {}
        try:
            teks, tabel = buka(browser, url)
            hasil = parser(teks, tabel)
        except Exception as e:
            print(f"  GAGAL: {e}")
        for kunci, (jual, beli) in hasil.items():
            if not wajar(jual, beli):
                print(f"  DITOLAK {kunci}: jual={jual} buyback={beli}")
                continue
            data = harga.setdefault(kunci, {"jual": None, "buyback": None})
            if jual is not None:
                data["jual"] = jual
                data["sumber"] = url
            if beli is not None:
                data["buyback"] = beli
                data.setdefault("sumber", url)
            data["status"] = "baru"
            data["diambil"] = sekarang
            print(f"  {kunci}: jual={jual} buyback={beli}")
        kurang = [k for k in diharapkan if k not in harga]
        if kurang or not hasil:
            gagal.append(nama)
            DEBUG.mkdir(exist_ok=True)
            (DEBUG / f"{nama}.txt").write_text(f"{url}\n\n{teks}", encoding="utf-8")

    berhasil = len(harga)
    for kunci, data in lama.items():
        if kunci not in harga or (harga[kunci]["jual"] is None and data.get("jual")):
            harga[kunci] = {**data, "status": "lama"}

    if not berhasil:
        print("::error::Semua sumber gagal, harga.json tidak diubah.")
        return 1
    OUTPUT.write_text(json.dumps(
        {"diperbarui": sekarang, "satuan": "IDR per gram (pecahan 1 gram)",
         "gagal": gagal, "harga": dict(sorted(harga.items()))},
        indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if gagal:
        print(f"::warning::Sumber bermasalah: {', '.join(gagal)}")
    return 0


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        kode = main(browser)
        browser.close()
    sys.exit(kode)
