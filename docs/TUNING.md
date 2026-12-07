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

## Root

Ten ROM **nie zawiera roota** — i nie da się go „dołożyć” do `system.img`, bo
`system` jest tylko odczytywany (erofs, dm-verity wyłączone, ale nadal ro).
Root robi się na **boot image**, którego `kx` nie buduje (jądro MediaTeka
zostaje Lenovo).

### Zanim wgrasz GSI — zrób kopię boot image

```bash
adb shell getprop ro.boot.slot_suffix       # _a u Ciebie; nie zakładaj na sztywno
S=$(adb shell getprop ro.boot.slot_suffix | tr -d '\r')
adb shell "su -c 'dd if=/dev/block/by-name/boot$S of=/sdcard/boot.img'"   # potrzebny root
adb pull /sdcard/boot.img
```

Bez roota na stocku: wyciągnij `boot.img` z firmware'u Lenovo (LMSA) — to ta
sama zawartość, tylko wygodniej. Ważne, żeby to był **ten sam build**
(`S130714_250118_ROW`).

Kopia jest potrzebna niezależnie: GSI podmienia tylko `system`, więc `boot`
zostaje Lenovo — i to jego patchuje Magisk. Bez kopii nie masz czym wrócić,
gdyby patch się nie udał.

### Magisk (rekomendowane)

1. Zainstaluj aplikację Magisk na tablecie.
2. *Install → Select and Patch a File* → wskaż `boot_a.img` z kopii wyżej.
3. Wyciągnij `magisk_patched-*.img` i wgraj:

```bash
adb reboot fastboot            # bootloader, nie fastbootd — boot to nie partycja logiczna
fastboot flash boot magisk_patched-*.img
fastboot reboot
```

Warunki, które muszą być spełnione (u Ciebie są):

* `vbmeta` z `flags=3` — bez tego AVB zatrzyma obraz po patchu
  (`docs/WGRANIE.md` §3),
* patch robisz **dla tego samego firmware** (`S130714_250118_ROW`); boot z
  innej wersji = brak bootu.

> 🟡 **Wywnioskowane, do potwierdzenia na sprzęcie:** GSI nie dotyka `boot`,
> więc Magisk patchuje ramdisk Lenovo i działa tak samo jak na stocku. To
> standardowa ścieżka „Magisk na GSI”, ale nie testowałem jej na TB350FU.

### KernelSU / APatch

Wymagają **własnego jądra** (KernelSU: patch jądra albo moduł GKI). Dla MT6789
nie ma publicznego źródła jądra od Lenovo, więc ta droga jest zamknięta bez
reverse-engineeringu. Nie obiecuję jej w tym repo.

### Co daje root, a czego nie naprawi

| Działa | Nadal nie zadziała |
|---|---|
| zRAM (`docs/TUNING.md` wyżej), `sysctl`, I/O scheduler | Dolby / profile PQ MediaTeka (brak wywołań z GSI) |
| moduły Magisk (LSPosed, ACC, Viper4Android) | Widevine L1 (zostaje L3) |
| odblokowanie zapisu w `system` (overlayfs) — ryzykowne | signature spoofing dla microG (potrzebna łatka frameworka) |
