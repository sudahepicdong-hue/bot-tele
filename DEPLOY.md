# Menjalankan bot 24 jam di server (VPS Linux + Docker)

1. Sewa VPS Linux kecil (1 vCPU / 512 MB sudah cukup), pasang Docker.
2. Salin folder ini ke server (tanpa `.env` lama jika token diganti):
   `scp -r bot-cuti user@IP_SERVER:~/bot-cuti`
3. Di server, buat `.env` (isi sama seperti `.env.example`):
   BOT_TOKEN, ADMIN_CHAT_ID, TOPIC_ID
4. Jalankan:
   ```
   cd ~/bot-cuti
   docker build -t bot-cuti .
   docker run -d --name bot-cuti --restart unless-stopped \
     --env-file .env -v bot-cuti-data:/data bot-cuti
   ```
   `--restart unless-stopped` membuat bot hidup lagi otomatis setelah server restart.
5. Lihat log: `docker logs -f bot-cuti`
6. Pindahkan data lama (opsional): salin `pending.json`, `approvers.json`,
   `pengajuan_cuti.csv` ke volume `/data`.

PENTING: setelah bot jalan di server, hentikan bot di laptop. Satu token tidak boleh
dipakai di dua tempat sekaligus.
