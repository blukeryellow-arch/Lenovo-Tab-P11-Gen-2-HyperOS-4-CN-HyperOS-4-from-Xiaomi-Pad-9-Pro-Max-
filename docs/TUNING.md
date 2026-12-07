# Tuning po pierwszym bootcie (TB350FU)

Wartości poniżej pochodzą z Twojego bugreportu — to nie są zgadywane„magiczne liczby”.

## 120 Hz

Tryby zgłoszone przez panel: `120`, `60`, `30` Hz; domyślny to **120 Hz**
(`defaultModeId=0`). Jeśli GSI zostanie na 60:

```bash
adb shell settings put system peak_refresh_rate 120
adb shell settings put system min_refresh_rate 120
adb shell dumpsys display | grep -iE "refresh|mRefreshRate"
```

## Rozdzielczość i gęstość

Panel: **1200×2000**, DPI **203.2 / 204.02**. GSI czasem ustawia 160 dpi
(wszystko za małe):

```bash
adb shell wm size            # ma być 1200x2000
adb shell wm density         # ma być ~204
adb shell wm density 204     # gdy jest inaczej
```

## zRAM (4 GB RAM to nie luksus)

```bash
adb shell cat /sys/block/zram0/disksize      # 0 = brak
adb shell "echo 4294967296 > /sys/block/zram0/disksize"   # wymaga roota
adb shell mkswap /dev/block/zram0 && adb shell swapon /dev/block/zram0
```

## Slot i partycje — do zapamiętania

* `super` = 9 663 676 416 B, grup `main_a`/`main_b` po 9 661 579 264 B
* `system_a` = 3 437 420 544 B, **erofs**
* `system_b` zajęty 142 970 880 B (nie jest pusty!)
* metadane liblp: wersja **10.2**, **3** sloty

Sprawdź sam: `adb shell lpdump -s /dev/block/by-name/super | head -40`
i porównaj z `python3 -m kx super super.img`.
