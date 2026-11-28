"""Bot Telegram pengajuan form cuti.

Alur: /cuti -> isi form langkah demi langkah -> konfirmasi -> dikirim ke chat HR/atasan
dengan tombol Setujui/Tolak -> pemohon otomatis diberi tahu hasilnya.
Semua pengajuan juga dicatat di pengajuan_cuti.csv.
"""
import csv
import html
import json
import logging
import os
import re
from datetime import date, datetime
from pathlib import Path

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    ConversationHandler, MessageHandler, filters,
)

load_dotenv()
TOKEN = os.environ["BOT_TOKEN"]
ADMIN_CHAT_ID = int(os.environ["ADMIN_CHAT_ID"])  # chat/grup HR yang menerima pengajuan
# Opsional: ID topik di grup forum. Kosong = pesan masuk ke topik General. Cari ID-nya dengan mengetik /id di topik itu.
TOPIC_ID = int(os.environ["TOPIC_ID"]) if os.environ.get("TOPIC_ID", "").strip() else None
# Folder data (CSV, pending, approvers). Di server, arahkan DATA_DIR ke disk/volume permanen.
DATA_DIR = Path(os.environ.get("DATA_DIR") or Path(__file__).parent)
DATA_DIR.mkdir(parents=True, exist_ok=True)
CSV_FILE = DATA_DIR / "pengajuan_cuti.csv"
PENDING_FILE = DATA_DIR / "pending.json"      # pengajuan yang menunggu approval
APPROVERS_FILE = DATA_DIR / "approvers.json"  # username approver -> ID Telegram

# Approval hanya dikirim ke APPROVER_USERNAME. Nama di NAMA_PENYETUJUI hanya tampil di pesan "sudah di approve".
APPROVERS = ["lcntshr", "SarmentoJr"]  # keduanya menerima approval; yang lebih dulu memutuskan, berlaku
NAMA_PENYETUJUI = ["SarmentoJr", "lcntshr"]


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _save(path: Path, data: dict):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

JENIS_CUTI = ["Annual Leave", "Sick Leave", "Marriage Leave", "Bereavement Leave"]
HARI_AKTIF = {0, 1, 2, 3, 4, 5}  # Senin-Sabtu (0=Senin ... 6=Minggu). Hari lain tidak dihitung sebagai cuti.
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
         "Agustus", "September", "Oktober", "November", "Desember"]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot-cuti")

NAMA, HRIS, JENIS, TGL_CUTI, DESTINASI, BERANGKAT, KEMBALI, KERJA, LAMPIRAN, KONFIRM = range(10)

# Aturan cuti
MAKS_ANNUAL = 14  # hari cuti aktif (Senin-Sabtu) maksimal untuk Annual Leave
WAJIB_LAMPIRAN = {  # jenis cuti -> contoh dokumen yang diminta
    "Sick Leave": "surat dokter atau hasil pemeriksaan",
    "Marriage Leave": "undangan, buku nikah, atau bukti pernikahan lain",
}


# ---------- util ----------
KOSONG = {"-", "–", "—", "--", "kosong", "skip", "/skip", "tidak ada", "tdk ada", "gak ada", "ga ada",
          "none", "n/a", "na", "nihil", "belum ada"}


def fmt(d: date | None) -> str:
    """Tanggal dalam bahasa Indonesia; '-' bila dikosongkan."""
    return "-" if d is None else f"{d.day} {BULAN[d.month - 1]} {d.year}"


NAMA_BULAN = {
    "januari": 1, "jan": 1, "january": 1, "februari": 2, "feb": 2, "pebruari": 2, "february": 2,
    "maret": 3, "mar": 3, "march": 3, "april": 4, "apr": 4, "mei": 5, "may": 5,
    "juni": 6, "jun": 6, "june": 6, "juli": 7, "jul": 7, "july": 7,
    "agustus": 8, "agu": 8, "agt": 8, "ags": 8, "aug": 8, "august": 8,
    "september": 9, "sep": 9, "sept": 9, "oktober": 10, "okt": 10, "oct": 10, "october": 10,
    "november": 11, "nov": 11, "nop": 11, "desember": 12, "des": 12, "dec": 12, "december": 12,
}


def parse_date(text: str, ref: date | None = None) -> date:
    """Terima tanggal dalam banyak bentuk: 10/12/2026, 10-12-26, 10.12.2026, 10122026, 2026-12-10,
    10 Desember 2026, 10 des 26, Desember 10 2026, atau tanpa tahun (10/12, 10 des).
    Tanpa tahun: dipakai tahun `ref` (default hari ini), dan tahun depan bila tanggalnya sudah lewat dari `ref`.
    ValueError bila tidak dikenali."""
    ref = ref or date.today()
    s = re.sub(r"\b(tanggal|tgl|tg)\b\.?", " ", text.lower()).replace(",", " ").strip()
    nums = [int(x) for x in re.findall(r"\d+", s)]
    words = re.findall(r"[a-z]+", s)
    d = mo = y = None

    if words:  # ada nama bulan
        bulan = [NAMA_BULAN[w] for w in words if w in NAMA_BULAN]
        if len(bulan) != 1 or len(bulan) != len([w for w in words if w not in ("th", "st", "nd", "rd", "of")]):
            raise ValueError
        mo = bulan[0]
        if len(nums) == 2:
            a, b = nums
            d, y = (a, b) if a <= 31 else (b, a)
        elif len(nums) == 1:
            d = nums[0]
        else:
            raise ValueError
    else:
        digits = re.fullmatch(r"\d+", s)
        if digits:  # tanpa pemisah: ddmm, ddmmyy, ddmmyyyy
            n = len(s)
            if n == 4:
                d, mo = int(s[:2]), int(s[2:])
            elif n == 6:
                d, mo, y = int(s[:2]), int(s[2:4]), int(s[4:])
            elif n == 8:
                d, mo, y = int(s[:2]), int(s[2:4]), int(s[4:])
            else:
                raise ValueError
        elif len(nums) == 3:
            if len(re.findall(r"\d+", s)[0]) == 4:  # tahun-bulan-tanggal
                y, mo, d = nums
            else:
                d, mo, y = nums
        elif len(nums) == 2:
            d, mo = nums
        else:
            raise ValueError

    if y is None:
        y = ref.year
        hasil = date(y, mo, d)
        if hasil < ref:
            hasil = date(y + 1, mo, d)
        return hasil
    if y < 100:
        y += 2000
    return date(y, mo, d)  # ValueError bila tanggal tidak ada


def parse_range(text: str) -> tuple[date, date]:
    """Rentang tanggal, dipisah dengan ' - ', 's/d', 'sd', 'sampai', 'hingga', atau tanda – / —."""
    parts = re.split(r"\s+(?:-|–|—|s/d|sd|sampai|hingga|to)\s+|\s*(?:–|—|s/d)\s*", text.strip(), maxsplit=1, flags=re.I)
    start = parse_date(parts[0])
    end = parse_date(parts[1], ref=start) if len(parts) == 2 else start
    if end < start:
        raise ValueError
    return start, end


def hitung_hari(mulai: date, selesai: date) -> int:
    """Jumlah hari cuti aktif (Senin-Sabtu) dalam rentang, termasuk tanggal mulai dan selesai."""
    n = (selesai - mulai).days + 1
    return sum(1 for i in range(n) if date.fromordinal(mulai.toordinal() + i).weekday() in HARI_AKTIF)


def ringkasan(d: dict) -> str:
    return (
        f"NAMA : {d['nama']}\n"
        f"HRIS : {d['hris']}\n"
        f"Jenis Cuti : {d['jenis']}\n"
        f"Tanggal Cuti : {fmt(d['mulai'])} s/d {fmt(d['selesai'])}\n"
        f"Cuti : {d['hari']} hari\n"
        f"Destinasi : {d['destinasi']}\n\n"
        f"Tanggal Berangkat: {fmt(d['berangkat'])}\n"
        f"Tanggal Kembali: {fmt(d['kembali'])}\n"
        f"Kembali Bekerja : {fmt(d['kerja'])}"
    )


def simpan_csv(req_id: str, user, d: dict, status: str = "Menunggu"):
    baru = not CSV_FILE.exists()
    with CSV_FILE.open("a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if baru:
            w.writerow(["ID", "Waktu", "Telegram", "Nama", "HRIS", "Jenis Cuti", "Mulai", "Selesai",
                        "Jumlah Hari", "Destinasi", "Berangkat", "Kembali", "Kembali Bekerja", "Status"])
        w.writerow([req_id, datetime.now().strftime("%Y-%m-%d %H:%M"),
                    f"@{user.username}" if user.username else user.id,
                    d["nama"], d["hris"], d["jenis"], d["mulai"], d["selesai"], d["hari"], d["destinasi"],
                    d["berangkat"] or "-", d["kembali"] or "-", d["kerja"], status])


# ---------- alur form ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    # Bot hanya bisa mengirim pesan pribadi ke orang yang sudah /start. Simpan ID approver di sini.
    if update.effective_chat.type == "private" and (user.username or "").lower() in [a.lower() for a in APPROVERS]:
        ap = _load(APPROVERS_FILE)
        ap[user.username.lower()] = user.id
        _save(APPROVERS_FILE, ap)
        await update.message.reply_text("Kamu terdaftar sebagai approver cuti. Permintaan approval akan dikirim ke chat ini.")
        return
    await update.message.reply_text("Halo! Ketik /cuti untuk mengajukan cuti. Ketik /batal kapan saja untuk membatalkan.")


def update_status_csv(req_id: str, status: str):
    if not CSV_FILE.exists():
        return
    with CSV_FILE.open(newline="", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    for r in rows:
        if r and r[0] == req_id:
            r[-1] = status
    with CSV_FILE.open("w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows(rows)


async def cek_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/id: tampilkan ID chat dan ID topik (kalau diketik di dalam topik grup forum)."""
    m = update.message
    baris = [f"ID chat: {m.chat_id}"]
    if m.is_topic_message and m.message_thread_id:
        baris.append(f"ID topik: {m.message_thread_id}")
    else:
        baris.append("ID topik: - (bukan di dalam topik, atau grup tidak memakai topik)")
    await m.reply_text("\n".join(baris))


KETENTUAN_CUTI = (
    "<b>Ketentuan Pengajuan Cuti</b>\n"
    "Sebelum mengisi form, mohon baca ketentuan berikut dengan saksama:\n\n"
    "🌴 <b>Annual Leave</b>\n"
    "• Wajib mencantumkan destinasi cuti.\n"
    "• Pengajuan cuti berikutnya baru dapat dilakukan setelah 1 bulan (30 hari) berlalu.\n"
    "• Maksimal 14 hari per pengajuan (untuk yang sudah melewati masa kerja selama 3 tahun).\n\n"
    "🤒 <b>Sick Leave</b>\n"
    "• Wajib melampirkan surat dari dokter.\n"
    "• Wajib melampirkan bukti pembayaran ke dokter, lengkap dengan surat diagnosis dokter.\n\n"
    "💍 <b>Marriage Leave</b>\n"
    "• Wajib melampirkan bukti undangan ke dalam HRIS dan juga ke form cuti ini agar pengajuan dapat disetujui.\n\n"
    "Terima kasih atas pengertiannya 🙏"
)


async def cuti_di_grup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Di grup, form tidak diisi di sini: arahkan pengguna ke chat pribadi dengan bot."""
    kb = [[InlineKeyboardButton("Silahkan Isi Form Cutinya", callback_data="isi_cuti")]]
    msg = await update.message.reply_text("Silahkan Isi Form Cuti nya", reply_markup=InlineKeyboardMarkup(kb))
    log.info("Balasan /cuti di grup terkirim, tombol: %s", msg.reply_markup)


async def buka_pribadi(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Tombol di grup ditekan: buka chat pribadi dengan bot dan mulai form (/start cuti)."""
    q = update.callback_query
    await q.answer(url=f"https://t.me/{context.bot.username}?start=cuti")


async def cuti(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(KETENTUAN_CUTI, parse_mode="HTML")
    await update.message.reply_text("Pengajuan cuti dimulai.\n\n1/8 - Nama lengkap kamu?")
    return NAMA


async def isi_nama(update, context):
    context.user_data["nama"] = update.message.text.strip()
    await update.message.reply_text("2/8 - Nomor HRIS kamu?")
    return HRIS


async def isi_hris(update, context):
    context.user_data["hris"] = update.message.text.strip()
    kb = [[InlineKeyboardButton(j, callback_data=f"jenis:{j}")] for j in JENIS_CUTI]
    await update.message.reply_text("3/8 - Pilih jenis cuti:", reply_markup=InlineKeyboardMarkup(kb))
    return JENIS


async def pilih_jenis(update, context):
    q = update.callback_query
    await q.answer()
    context.user_data["jenis"] = q.data.split(":", 1)[1]
    await q.edit_message_text(f"3/8 - Jenis cuti: {context.user_data['jenis']}")
    await q.message.reply_text(
        "4/8 - Tanggal cuti (mulai - selesai), format bebas.\n"
        "Contoh: 10/12/2026 - 12/12/2026 atau 10 Des - 12 Des 2026\nUntuk 1 hari cukup satu tanggal."
    )
    return TGL_CUTI


async def isi_tgl_cuti(update, context):
    try:
        mulai, selesai = parse_range(update.message.text)
    except ValueError:
        await update.message.reply_text(
            "Tanggal tidak dikenali. Contoh: 10/12/2026 - 12/12/2026 atau 10 Des - 12 Des 2026 "
            "(tanggal selesai tidak boleh sebelum mulai).")
        return TGL_CUTI
    d = context.user_data
    d["mulai"], d["selesai"] = mulai, selesai
    d["hari"] = hitung_hari(mulai, selesai)
    if d["hari"] == 0:
        await update.message.reply_text("Rentang itu tidak berisi hari kerja (Senin-Sabtu). Masukkan tanggal cuti lain.")
        return TGL_CUTI
    if d.get("jenis") == "Annual Leave" and d["hari"] > MAKS_ANNUAL:
        await update.message.reply_text(
            f"Peringatan: Annual Leave maksimal {MAKS_ANNUAL} hari, sedangkan tanggal yang kamu pilih "
            f"berjumlah {d['hari']} hari (Senin-Sabtu).\n\n"
            f"Silahkan ubah tanggal cuti agar tidak lebih dari {MAKS_ANNUAL} hari, lalu kirim lagi.")
        return TGL_CUTI
    await update.message.reply_text(
        f"Lama cuti: {d['hari']} hari (Senin-Sabtu, hari Minggu tidak dihitung).\n\n5/8 - Destinasi / tujuan cuti?")
    return DESTINASI


async def isi_destinasi(update, context):
    context.user_data["destinasi"] = update.message.text.strip()
    await update.message.reply_text(
        "6/8 - Tanggal berangkat? (format bebas, contoh: 10/12/2026 atau 10 Des 2026)\n"
        "Kalau tidak ada, ketik - (strip).")
    return BERANGKAT


def kosong(text: str) -> bool:
    """True bila pengguna mengosongkan isian: '-', 'kosong', 'skip', 'tidak ada', dan sejenisnya."""
    return text.strip().lower() in KOSONG


async def isi_berangkat(update, context):
    if kosong(update.message.text):
        context.user_data["berangkat"] = None
    else:
        try:
            context.user_data["berangkat"] = parse_date(update.message.text)
        except ValueError:
            await update.message.reply_text(
                "Tanggal tidak dikenali. Contoh: 10/12/2026 atau 10 Des 2026. Kalau tidak ada, ketik - (strip).")
            return BERANGKAT
    await update.message.reply_text("7/8 - Tanggal kembali? (kalau tidak ada, ketik - )")
    return KEMBALI


async def isi_kembali(update, context):
    d = context.user_data
    if kosong(update.message.text):
        d["kembali"] = None
    else:
        try:
            d["kembali"] = parse_date(update.message.text, ref=d["berangkat"] or date.today())
            if d["berangkat"] and d["kembali"] < d["berangkat"]:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "Tanggal tidak dikenali atau sebelum tanggal berangkat. Contoh: 10/12/2026 atau 10 Des 2026. "
                "Kalau tidak ada, ketik - (strip).")
            return KEMBALI
    await update.message.reply_text("8/8 - Tanggal kembali bekerja?")
    return KERJA


async def isi_kerja(update, context):
    d = context.user_data
    try:
        d["kerja"] = parse_date(update.message.text, ref=d["kembali"] or d["selesai"])
        if d["kembali"] and d["kerja"] < d["kembali"]:
            raise ValueError
    except ValueError:
        await update.message.reply_text("Tanggal tidak dikenali atau sebelum tanggal kembali. Contoh: 10/12/2026 atau 10 Des 2026.")
        return KERJA
    if d["jenis"] in WAJIB_LAMPIRAN:
        await update.message.reply_text(
            f"Untuk {d['jenis']}, kamu wajib melampirkan dokumen atau foto sebagai bukti "
            f"({WAJIB_LAMPIRAN[d['jenis']]}).\n\nKirim file atau fotonya di sini. Boleh lebih dari satu, tidak ada batas jumlah. "
            "Tekan Selesai setelah semuanya terkirim. Pengajuan baru bisa dikirim setelah ada lampiran.")
        return LAMPIRAN
    return await tampil_ringkasan(update.message, d)


async def tampil_ringkasan(message, d: dict):
    kb = [[InlineKeyboardButton("Kirim", callback_data="kirim"),
           InlineKeyboardButton("Batal", callback_data="batal")]]
    extra = f"\n\nLampiran: {len(d['lampiran'])} file terlampir" if d.get("lampiran") else ""
    await message.reply_text("Periksa form kamu:\n\n" + ringkasan(d) + extra, reply_markup=InlineKeyboardMarkup(kb))
    return KONFIRM


async def isi_lampiran(update, context):
    """Terima lampiran satu per satu tanpa batas jumlah. Lanjut ke ringkasan setelah tombol Selesai ditekan."""
    m, d = update.message, context.user_data
    d.setdefault("lampiran", []).append(
        {"tipe": "photo", "file_id": m.photo[-1].file_id} if m.photo
        else {"tipe": "document", "file_id": m.document.file_id})
    # Hapus konfirmasi sebelumnya supaya tidak menumpuk saat banyak file dikirim sekaligus.
    if d.get("_lamp_msg"):
        try:
            await context.bot.delete_message(m.chat_id, d["_lamp_msg"])
        except Exception:
            pass
    kb = [[InlineKeyboardButton("Selesai", callback_data="lamp_selesai")]]
    konf = await m.reply_text(
        f"{len(d['lampiran'])} lampiran diterima. Kirim lampiran lain kalau masih ada (tidak ada batas jumlah), "
        "atau tekan Selesai.", reply_markup=InlineKeyboardMarkup(kb))
    d["_lamp_msg"] = konf.message_id
    return LAMPIRAN


async def lampiran_selesai(update, context):
    q = update.callback_query
    d = context.user_data
    await q.answer()
    if not d.get("lampiran"):
        await q.message.reply_text("Belum ada lampiran. Kirim dokumen atau foto dulu.")
        return LAMPIRAN
    await q.edit_message_text(f"{len(d['lampiran'])} lampiran diterima.")
    d.pop("_lamp_msg", None)
    return await tampil_ringkasan(q.message, d)


async def lampiran_wajib(update, context):
    jenis = context.user_data.get("jenis", "")
    if context.user_data.get("lampiran"):
        await update.message.reply_text("Kirim dokumen atau foto lain kalau masih ada, atau tekan tombol Selesai.")
        return LAMPIRAN
    await update.message.reply_text(
        f"Peringatan: {jenis} wajib melampirkan dokumen atau foto sebagai bukti "
        f"({WAJIB_LAMPIRAN.get(jenis, 'bukti pendukung')}). Pengajuan belum bisa dikirim tanpa lampiran.\n\n"
        "Kirim file atau foto, bukan teks. Ketik /batal untuk membatalkan.")
    return LAMPIRAN


async def konfirmasi(update, context):
    q = update.callback_query
    await q.answer()
    if q.data == "batal":
        context.user_data.clear()
        await q.edit_message_text("Pengajuan dibatalkan.")
        return ConversationHandler.END

    d, user = context.user_data, q.from_user
    req_id = "CT-" + datetime.now().strftime("%y%m%d%H%M%S")
    simpan_csv(req_id, user, d)
    teks_form = ringkasan(d)
    pengirim = f"@{user.username}" if user.username else user.full_name

    # 1) Form masuk ke grup dengan status menunggu approval.
    grup_msg = await context.bot.send_message(
        ADMIN_CHAT_ID,
        f"Izin mengajukan cuti sir {' '.join(f'@{n}' for n in NAMA_PENYETUJUI)} dari {html.escape(pengirim)}\n\n"
        f"{html.escape(teks_form)}\n\n"
        "Status: menunggu approval",
        parse_mode="HTML", message_thread_id=TOPIC_ID)

    pending = _load(PENDING_FILE)
    pending[req_id] = {"user_id": user.id, "full_name": user.full_name, "form": teks_form,
                       "grup_msg_id": grup_msg.message_id, "pengirim": pengirim}
    _save(PENDING_FILE, pending)

    # 2) Permintaan approval dikirim ke approver lewat chat pribadi.
    ap_ids = _load(APPROVERS_FILE)
    kb = [[InlineKeyboardButton("Setujui", callback_data=f"ap:y:{req_id}"),
           InlineKeyboardButton("Ditinjau", callback_data=f"ap:r:{req_id}"),
           InlineKeyboardButton("Tolak", callback_data=f"ap:n:{req_id}")]]
    lamp = d.get("lampiran") or []
    pesan_ap, gagal = {}, []
    for nama in APPROVERS:
        approver_id = ap_ids.get(nama.lower())
        if not approver_id:
            gagal.append(nama)
            continue
        try:
            for i, item in enumerate(lamp, 1):  # bukti dikirim hanya ke approver (pribadi), tidak ke grup
                kirim = context.bot.send_photo if item["tipe"] == "photo" else context.bot.send_document
                await kirim(approver_id, item["file_id"],
                            caption=f"Lampiran {i}/{len(lamp)} pengajuan {req_id} ({d['jenis']}) dari {pengirim}")
            m = await context.bot.send_message(
                approver_id,
                f"Permintaan approval cuti ({req_id}) dari {pengirim}\n\n{teks_form}"
                + (f"\n\nLampiran: {len(lamp)} file (dikirim di atas)" if lamp else ""),
                reply_markup=InlineKeyboardMarkup(kb))
            pesan_ap[str(approver_id)] = m.message_id
        except Exception:
            log.exception("Gagal mengirim approval ke @%s", nama)
            gagal.append(nama)
    pending[req_id]["pesan_approver"] = pesan_ap
    _save(PENDING_FILE, pending)
    if gagal:
        await context.bot.send_message(
            ADMIN_CHAT_ID,
            f"Approval {req_id} belum terkirim ke {' '.join('@' + n for n in gagal)}: "
            "harus menekan /start di chat pribadi dengan bot ini.",
            message_thread_id=TOPIC_ID)

    await q.edit_message_text(
        f"Pengajuan {req_id} terkirim dan menunggu approval. Kamu akan diberi tahu setelah diproses.\n\n" + teks_form)
    context.user_data.clear()
    return ConversationHandler.END


async def batal(update, context):
    context.user_data.clear()
    await update.message.reply_text("Pengajuan dibatalkan.")
    return ConversationHandler.END


# ---------- keputusan HR ----------
async def keputusan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q.from_user.id not in {_load(APPROVERS_FILE).get(a.lower()) for a in APPROVERS}:
        await q.answer("Hanya approver yang boleh menekan tombol ini.", show_alert=True)
        return
    _, hasil, req_id = q.data.split(":")
    pending = _load(PENDING_FILE)

    if hasil == "r":  # Ditinjau: kabari pemohon di grup, pengajuan tetap menunggu keputusan akhir
        data = pending.get(req_id)
        if not data:
            await q.answer("Pengajuan ini sudah diproses.", show_alert=True)
            await q.edit_message_reply_markup(None)
            return
        if data.get("ditinjau"):
            await q.answer("Pemohon sudah diberi tahu bahwa pengajuannya ditinjau.", show_alert=True)
            return
        data["ditinjau"] = True
        _save(PENDING_FILE, pending)
        update_status_csv(req_id, "Ditinjau")
        pengirim = data.get("pengirim", "")
        sebut = (html.escape(pengirim) if pengirim.startswith("@")
                 else f'<a href="tg://user?id={data["user_id"]}">{html.escape(data["full_name"])}</a>')
        await context.bot.send_message(
            ADMIN_CHAT_ID, f"Pengajuan cutimu masih ditinjau {sebut}", parse_mode="HTML", message_thread_id=TOPIC_ID)
        await q.answer("Pemohon diberi tahu di grup. Kamu masih bisa memilih Setujui atau Tolak.", show_alert=True)
        return

    data = pending.pop(req_id, None)
    if not data:
        await q.answer("Pengajuan ini sudah diproses.", show_alert=True)
        await q.edit_message_reply_markup(None)
        return
    _save(PENDING_FILE, pending)

    setuju = hasil == "y"
    status = "Disetujui" if setuju else "Ditolak"
    await q.answer(status)
    await q.edit_message_text(f"{q.message.text}\n\nStatus: {status}")
    update_status_csv(req_id, status)

    # Approver lain: tandai permintaannya sudah diputuskan dan hapus tombol.
    for chat, mid in (data.get("pesan_approver") or {}).items():
        if int(chat) == q.from_user.id:
            continue
        try:
            await context.bot.edit_message_text(
                f"{q.message.text}\n\nStatus: {status} oleh @{q.from_user.username or q.from_user.full_name}",
                chat_id=int(chat), message_id=mid)
        except Exception:
            log.warning("Gagal memperbarui pesan approval approver lain untuk %s", req_id)

    mention =f'<a href="tg://user?id={data["user_id"]}">{html.escape(data["full_name"])}</a>'
    if data.get("grup_msg_id"):
        try:
            # Tandai pesan "menunggu" di grup dengan hasil akhirnya.
            await context.bot.edit_message_text(
                f"Pengajuan cuti {req_id}: {status}", chat_id=ADMIN_CHAT_ID, message_id=data["grup_msg_id"])
        except Exception:
            log.warning("Gagal mengubah pesan grup untuk %s", req_id)

    if setuju:
        # 1) Pesan form cuti ke grup, 2) pesan kedua yang menandai pemohon.
        sapaan = " ".join(f"@{n}" for n in NAMA_PENYETUJUI)
        await context.bot.send_message(
            ADMIN_CHAT_ID, f"Izin mengajukan cuti sir {sapaan}\n\n{html.escape(data['form'])}", parse_mode="HTML",
            message_thread_id=TOPIC_ID)
        penyetuju = " dan ".join(f"@{n}" for n in NAMA_PENYETUJUI)
        await context.bot.send_message(
            ADMIN_CHAT_ID,
            f"{mention} Cuti Mu Sudah Di Approve oleh {penyetuju}, silahkan isi Google Form dan HRIS ✈️",
            parse_mode="HTML", message_thread_id=TOPIC_ID)
    else:
        await context.bot.send_message(
            ADMIN_CHAT_ID, f"{mention} pengajuan cuti {req_id} kamu ditolak.", parse_mode="HTML",
            message_thread_id=TOPIC_ID)
    log.info("%s -> %s", req_id, status)


def main():
    app = Application.builder().token(TOKEN).build()
    teks = filters.TEXT & ~filters.COMMAND
    form = ConversationHandler(
        # Form hanya bisa dimulai di chat pribadi: lewat /cuti atau tautan dari grup (/start cuti).
        entry_points=[
            CommandHandler("cuti", cuti, filters=filters.ChatType.PRIVATE),
            MessageHandler(filters.ChatType.PRIVATE & filters.Regex(r"^/start(@\w+)? cuti$"), cuti),
        ],
        states={
            NAMA: [MessageHandler(teks, isi_nama)],
            HRIS: [MessageHandler(teks, isi_hris)],
            JENIS: [CallbackQueryHandler(pilih_jenis, pattern=r"^jenis:")],
            TGL_CUTI: [MessageHandler(teks, isi_tgl_cuti)],
            DESTINASI: [MessageHandler(teks, isi_destinasi)],
            BERANGKAT: [MessageHandler(teks, isi_berangkat)],
            KEMBALI: [MessageHandler(teks, isi_kembali)],
            KERJA: [MessageHandler(teks, isi_kerja)],
            LAMPIRAN: [CallbackQueryHandler(lampiran_selesai, pattern=r"^lamp_selesai$"),
                       MessageHandler(filters.PHOTO | filters.Document.ALL, isi_lampiran),
                       MessageHandler(~filters.COMMAND, lampiran_wajib)],
            KONFIRM: [CallbackQueryHandler(konfirmasi, pattern=r"^(kirim|batal)$")],
        },
        fallbacks=[CommandHandler("batal", batal)],
    )
    app.add_handler(form)  # sebelum /start biasa, supaya "/start cuti" masuk ke form
    app.add_handler(CommandHandler("id", cek_id))
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cuti", cuti_di_grup, filters=filters.ChatType.GROUPS))
    app.add_handler(CallbackQueryHandler(buka_pribadi, pattern=r"^isi_cuti$"))
    app.add_handler(CallbackQueryHandler(keputusan, pattern=r"^ap:"))
    app.run_polling()


if __name__ == "__main__":
    main()
