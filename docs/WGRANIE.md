# Wgranie — krok po kroku (TB350FU)

Wszystko poniżej zakłada **odblokowany bootloader** (bez tego nic nie zadziała)
i Windows/Linux z `adb`/`fastboot` z platform-tools. **Nie blokuj ponownie bootloadera**
po wgraniu custom systemu.

## 0. Pobierz i przygotuj obraz

Pobierz z [GitHub Releases](https://github.com/blukeryellow-arch/Lenovo-Tab-P11-Gen-2-HyperOS-4-CN-HyperOS-4-from-Xiaomi-Pad-9-Pro-Max-/releases/tag/tb350fu-aosp13-microg-48567815121)
plik `system.img.xz`, `SHA256SUMS.download.txt` i `SHA256SUMS.txt`. W Windows
zainstaluj 7-Zip; w Linux/macOS użyj `xz`.

Linux/macOS:

```bash
sha256sum -c SHA256SUMS.download.txt
xz -dk system.img.xz              # tworzy pełny system.img (~3.44 GB)
sha256sum -c SHA256SUMS.txt       # musi zwrócić OK
```

Windows PowerShell: sprawdź hash `system.img.xz` według `SHA256SUMS.download.txt`,
rozpakuj go 7-Zip do `system.img`, a następnie porównaj:

```powershell
Get-FileHash .\system.img -Algorithm SHA256
```

Hash `system.img` musi być równy wpisowi z `SHA256SUMS.txt`:
`09727cb45094f1b83dbdbbfa955876ff9fb917cff9a3a3987d0dce292f9ebf66`.

## 1. Sprawdź, co masz

```bash
adb devices                      # tablet widoczny?
adb shell getprop ro.product.device      # ma być: TB350FU
adb shell getprop ro.build.version.sdk   # ma być: 33 (stock)
```

## 2. Kopia zapasowa — obowiązkowo

`fastboot -w` wykasuje wszystkie dane użytkownika. Skopiuj zdjęcia, pliki,
notatki, komunikatory i kody odzyskiwania na komputer/chmurę. Przykładowo:

```bash
adb pull /sdcard/DCIM ./TB350FU-backup/DCIM
adb pull /sdcard/Pictures ./TB350FU-backup/Pictures
adb pull /sdcard/Download ./TB350FU-backup/Download
adb pull /sdcard/Documents ./TB350FU-backup/Documents
```

`adb backup` jest przestarzałe i na Androidzie 13 nie gwarantuje kopii danych
aplikacji — nie traktuj go jako pełnego backupu. Dla aplikacji użyj ich własnego
eksportu/kopii chmurowej. Obrazy partycji Lenovo (na wypadek powrotu) ściągnij
przez LMSA / Rescue and Smart Assistant **zanim** cokolwiek wgrasz.

## 3. vbmeta — wyłączenie weryfikacji (raz, pomiń jeśli już zrobione)

Masz gotowe pliki: `vbmeta-FLAGS3-TB350FU_S130714.zip` (w Drive).
To Twój stockowy vbmeta z `flags=3` na offsecie 120. Używaj ich tylko wtedy,
gdy fingerprint stocka odpowiada `S130714_250118_ROW`; nie bierz vbmeta z innego
modelu/wersji. Rozpakuj ZIP. Z działającego Androida wejdź do bootloadera,
sprawdź połączenie i wgraj te trzy pliki (to nie jest FastbootD):

```bash
adb reboot bootloader
fastboot devices
fastboot flash vbmeta        vbmeta-FLAGS3/vbmeta.img
fastboot flash vbmeta_system vbmeta-FLAGS3/vbmeta_system.img
fastboot flash vbmeta_vendor vbmeta-FLAGS3/vbmeta_vendor.img
fastboot reboot fastboot              # przejście do FastbootD
```

Jeśli bootloader zgłosi `partition not found` dla któregoś pliku, **zatrzymaj się**
i zapisz komunikat — nie próbuj zastępować go innym vbmeta.

Kontrola (opcjonalna, bez tego można żyć):

```bash
python3 -m kx avb vbmeta-FLAGS3/vbmeta.img
# vbmeta.img: SHA256_RSA2048 (podpisany), avb 1.0, endian=big, flags=3
#            -> verity OFF, verification OFF
```

> Podpis w vbmeta jest po patchu nieaktualny — to normalne, dokładnie to samo
> robi `fastboot --disable-verity`. Odblokowany bootloader tego nie egzekwuje.

## 4. Wgranie systemu

Procedura jest **zgodna z dokumentacją Google** (GSI) i z realiami dynamicznych
partycji: `erase` → `flash` → `-w` → reboot.

### 4.0. Sprawdź tryb i slot — zanim cokolwiek skasujesz

```bash
adb reboot fastboot                  # wejście do FastbootD, nie bootloadera
fastboot devices                     # urządzenie musi być widoczne
fastboot getvar is-userspace          # powinno zwrócić yes (FastbootD)
fastboot getvar current-slot         # dla tego poradnika oczekujemy a
fastboot getvar all 2>&1 | grep -E "is-logical|partition-size:system|partition-size:product"
```

Profil urządzenia i rozmiar obrazu są dla slotu `_a`. **Jeśli slot nie jest `a`,
przerwij i dopytaj — nie wpisuj na ślepo komend z `_a`.** Używaj nazw logicznych
z sufiksem aktywnego slotu (tu `system_a`). Na tym fastbootd alias bez sufiksu
może wskazać nie to, czego oczekujesz; nie uznawaj samego `OKAY` za potwierdzenie,
że zapisano właściwy slot.

### 4a. Ten obraz mieści się w obecnym `system_a` (dokładnie 3 437 420 544 B)

Nie usuwaj `product_a` i nie zmieniaj rozmiaru partycji dla tego buildu.
W FastbootD, po potwierdzeniu slotu `a`:

```bash
fastboot erase system_a
fastboot flash system_a system.img
fastboot -w                          # kasuje dane użytkownika; wymagane przy zmianie ROM-u
fastboot reboot
```

`fastboot flash` powinien zakończyć się `OKAY`. Jeśli pojawi się błąd rozmiaru,
partycji lub slotu, **zatrzymaj się** — nie wykonuj sekcji 4b/4c ani nie kasuj
`product_a`; zapisz pełny komunikat i sprawdź go przed dalszymi zmianami.

### 4b. Gdy fastboot mówi `Not enough space to resize partition`

To **oficjalny** przypadek z dokumentacji Google. Rozwiązanie: zwolnij miejsce,
kasując `product` w aktywnym slocie (u Ciebie `product_a` = 2,48 GB).

```bash
fastboot getvar all 2>&1 | grep "is-logical"     # nazwy z sufiksem!
fastboot delete-logical-partition product_a      # zwalnia ~2,48 GB w grupie main_a
fastboot erase system_a
fastboot flash system_a system.img
fastboot -w
fastboot reboot
```

> **Konsekwencja:** partycji `product` już nie ma. AOSP GSI jej nie potrzebuje, ale
> **razem z nią znikają aplikacje Lenovo z `product_a`** — w tym obsługa rysika
> (Lenovo Pen / Precision Pen 2). Rysik zostanie wskaźnikiem bez przycisków
> i bez przypisanych funkcji.
> Powrót do stocka odtwarza partycję: flashtool Lenovo / LMSA przy pełnym wgraniu
> firmware. **Dlatego stock firmware musi być pobrany PRZED tym krokiem.**

> **Zanim użyjesz 4b:** jeśli Twój `system.img` jest nie większy niż `system_a`
> (a tak jest przy domyślnym rozmiarze z profilu), wystarczy **4a**. 4b to
> obejście tylko dla obrazu większego niż obecna partycja.

### 4c. Alternatywa bez kasowania `product` — powiększenie `system_a`

W grupie `main_a` jest 2,79 GB wolnego, więc można powiększyć sam `system`:

```bash
fastboot delete-logical-partition system_a
fastboot create-logical-partition system_a 3437420544     # dokładnie rozmiar obrazu
fastboot flash system_a system.img
fastboot -w
fastboot reboot
```

Rozmiar bierz z `work/reports/package.json` (`systemSize`). Nie podawaj większego
niż plik — reszta zostanie zerami.

### 4d. Slot B (eksperymenty bez ruszania slotu A)

Slot B ma zajęte tylko ~139 MB `system_b`, więc jest tam dużo miejsca. Bezpieczna
droga to **DSU** (DSU Sideloader + obraz systemu). `fastboot --set-active=b` bez
działającego systemu na B = tablet bez bootu.

## 5. Pierwszy boot

Może potrwać **5–15 minut** (dexopt + idmap2 na GSI). Ekran może mrugnąć kilka razy.
Nie przerywaj.

Po bootcie sprawdź:

```bash
adb shell getprop ro.mysticalos.edition      # aosp17-microg
adb shell getprop ro.mysticalos.look         # aosp17-style
adb shell getprop ro.build.version.sdk       # 33  <- framework jest A13, tak ma być
adb shell getprop ro.vendor.build.version.sdk  # 31 <- vendor Lenovo, nietknięty
adb shell pm list packages | grep -E "microg|gms|vending"
#   package:com.google.android.gms     <- to microG (GmsCore), nie Google
#   package:com.google.android.gsf     <- GsfProxy
#   package:com.android.vending        <- FakeStore
adb shell dumpsys package com.google.android.gms | grep -E "versionName|codePath"
```

## 6. Gdyby coś nie tak

**Tablet wisi na logo, ale ADB odpowiada** — najlepsza sytuacja:

```bash
adb root && adb logcat -d > boot.log
adb shell logcat -b all -d | grep -iE "FATAL|AndroidRuntime|avc: denied|linker|vndk" > err.log
```

Najczęstsze przyczyny i co znaczą:

| Objaw w logu | Przyczyna | Co zrobić |
|---|---|---|
| `avc: denied` masowo | SELinux — brak kontekstu dla plików microG | zgłoś log; obejście: `setenforce 0` w `adb shell` na próbę |
| `CANNOT LINK EXECUTABLE ... library "libX.so" not found` | brak biblioteki z vendora | `kx libs` na drzewie + porównanie z `vendor/lib64` |
| `FATAL EXCEPTION` w `com.android.systemui` | niezgodność frameworka GSI z vendorem | zgłoś log — to zwykle znaczy „GSI za nowe dla tego vendora” |
| bootloop bez ADB | za daleko | `fastboot flash system` stockowego obrazu Lenovo (LMSA) |

**Powrót do stocka:**

```bash
fastboot flash vbmeta        STOCK-ORYGINAL/vbmeta.img
fastboot flash vbmeta_system STOCK-ORYGINAL/vbmeta_system.img
fastboot flash vbmeta_vendor STOCK-ORYGINAL/vbmeta_vendor.img
# potem pełny stock S130714_250118_ROW przez LMSA / flashtool
```

## 7. Po pierwszym udanym bootcie

```bash
# microG: nadaj uprawnienia do lokalizacji (jednorazowo)
adb shell pm grant com.google.android.gms android.permission.ACCESS_FINE_LOCATION
adb shell pm grant com.google.android.gms android.permission.ACCESS_COARSE_LOCATION

# 120 Hz, jeśli system został na 60
adb shell settings put system peak_refresh_rate 120
adb shell settings put system min_refresh_rate 120
adb shell dumpsys display | grep -i refresh
```
