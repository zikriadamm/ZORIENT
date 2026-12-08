---
workflow: general-video
flow: automation
storyboard: no
mode: autonomous
aspect: 1920x1080
language: id
duration: 52
---

## Frame 1 — Konsep & Anatomi 5-Minute ORB (0s–8s)
- status: animated
- src: index.html#scene-intro
- rules: spring-pop-entrance, svg-path-draw, sine-wave-loop
- beat: Memperkenalkan aturan dasar 5-Minute ORB dan anatomi 1 candle M5 pembuka (Entry Close, SL di ekor seberang, Trigger BE 1:1, Target TP 1:3) serta mengapa aturan mentah jeblok di 2026.

## Frame 2 — Contoh Entry yang SALAH / Jebakan Judas Swing (8s–23s)
- status: animated
- src: index.html#scene-wrong
- rules: svg-path-draw, spring-pop-entrance
- beat: Memperagakan grafik M5 di mana harga berada di bawah EMA 200 menurun, muncul candle hijau 09:30 NY berekor panjang (body <40%, lebar 28 poin = SL -280 USC), trader entry BUY buta di pucuk, lalu harga langsung berbalik menghantam SL penuh.

## Frame 3 — Contoh Entry yang BENAR / Setup COMEX + Auto-BE 1:1 (23s–41s)
- status: animated
- src: index.html#scene-right
- rules: svg-path-draw, spring-pop-entrance
- beat: Memperagakan grafik M5 XAUUSD jam buka COMEX 08:20 NY (21:20 WITA) di atas EMA 200 menanjak, candle hijau padat (body 68% >=40%, lebar 6 poin = SL -60 USC), harga menyentuh 1:1 sehingga garis SL bergeser naik ke Break-Even (risiko 0 USC), tahan retest kecil, lalu tembus TP 1:3 (+180 USC).

## Frame 4 — Perbandingan Hasil Akun 1.000 USC & SOP 4 Syarat (41s–52s)
- status: animated
- src: index.html#scene-summary
- rules: spring-pop-entrance, counting-dynamic-scale
- beat: Membandingkan hasil akhir modal 1.000 USC (0.10 lot) antara Cara Salah (0 USC / Margin Call) vs Cara Benar (3.254,5 USC / +225,4%, saldo terendah 854,5 USC) lengkap dengan 4 poin checklist eksekusi harian.
