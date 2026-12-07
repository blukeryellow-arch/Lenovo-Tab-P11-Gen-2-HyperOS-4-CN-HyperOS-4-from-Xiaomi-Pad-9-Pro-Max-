# Wgranie — krok po kroku (TB350FU)

Wszystko poniżej zakłada **odblokowany bootloader** (bez tego nic nie zadziała)
i Windows/Linux z `adb`/`fastboot` z platform-tools.

## 1. Sprawdź, co masz

```bash
adb devices                      # tablet widoczny?
adb shell getprop ro.product.device      # ma być: TB350FU
adb shell getprop ro.build.version.sdk   # ma być: 33 (stock)
```

## 2. Kopia zapasowa — obowiązkowo

```bash
adb shell settings get secure android_id            # zapisz
adb backup -apk -shared -all -f tablet.ab           # stare, ale lepsze niż nic
adb pull /sdcard/Download                            # swoje pliki
```

Obrazy partycji Lenovo (na wypadek powrotu) ściągnij z LMSA / Rescue and Smart
Assistant **zanim** cokolwiek wgrasz.

## 3. vbmeta — wyłączenie weryfikacji (raz)

Masz gotowe pliki: `vbmeta-FLAGS3-TB350FU_S130714.zip` (w Drive).
To Twój stockowy vbmeta z `flags=3` na offsecie 120.

```bash
fastboot flash vbmeta        vbmeta-FLAGS3/vbmeta.img
fastboot flash vbmeta_system vbmeta-FLAGS3/vbmeta_system.img
fastboot flash vbmeta_vendor vbmeta-FLAGS3/vbmeta_vendor.img
```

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
partycji. Kolejność ma znaczenie: `erase` → `flash` → `-w` → reboot.

### 4.0. Sprawdź slot i rozmiar — zanim cokolwiek skasujesz

```bash
adb reboot fastboot                  # FastbootD, NIE bootloader
fastboot getvar current-slot         # u Ciebie: a
fastboot getvar all 2>&1 | grep -E "is-logical|partition-size:system|partition-size:product"
```

Wszystko poniżej pisz z sufiksem **aktywnego slotu** (`_a` u Ciebie). Nazwy bez
sufiksu (`product`, `system_ext`) są na nowszych fastbootd **cicho ignorowane** —
dostajesz `OKAY`, a miejsce się nie zwalnia. To najczęstsza pułapka.

### 4a. Gdy obraz mieści się w obecnym `system_a` (3 437 420 544 B)

```bash
fastboot erase system                # dokumentacja Google robi erase przed flash
fastboot flash system system.img
fastboot -w                          # wyczyść dane: stary /data = bootloop
fastboot reboot
```

### 4b. Gdy fastboot mówi `Not enough space to resize partition`

To **oficjalny** przypadek z dokumentacji Google. Rozwiązanie: zwolnij miejsce,
kasując `product` w aktywnym slocie (u Ciebie `product_a` = 2,48 GB).

```bash
# 1) najpierw zobacz, co realnie istnieje (nazwy z sufiksem!)
fastboot getvar all 2>&1 | grep "is-logical"

# 2) skasuj product aktywnego slotu — to zwalnia ~2,48 GB w grupie main_a
fastboot delete-logical-partition product_a

# 3) teraz system urośnie do rozmiaru obrazu
fastboot erase system
fastboot flash system system.img
fastboot -w
fastboot reboot
```

> **Konsekwencja:** nie ma już partycji `product`. AOSP GSI nie potrzebuje jej
> do działania, ale powrót do stocka wymaga jej odtworzenia — robi to flashtool
> Lenovo / LMSA przy pełnym wgraniu firmware. **Dlatego stock firmware musi być
> pobrany PRZED tym krokiem.**

### 4c. Alternatywa bez kasowania `product` — zmiana rozmiaru `system_a`

Jeśli w grupie `main_a` jest dość wolnego miejsca (u Ciebie 2,79 GB), można
powiększyć sam `system`:

```bash
fastboot delete-logical-partition system_a
fastboot create-logical-partition system_a 3437420544     # dokładnie rozmiar obrazu
fastboot flash system system.img
fastboot -w
fastboot reboot
```

Rozmiar bierz z `work/reports/package.json` (`systemSize`). Nie podawaj większego
niż plik — reszta zostanie zerami.

### 4d. Slot B (eksperymenty bez ruszania slotu A)

Slot B ma zajęte tylko ~139 MB `system_b`, więc jest tam dużo miejsca. Bezpieczna
droga to **DSU** (DSU Sideloader + obraz systemu) — nie nadpisuje slotu A.
`fastboot --set-active=b` bez działającego systemu na B = tablet bez bootu.

### 4e. Po wgraniu — czego Google nie mówi, a jest ważne u Ciebie

* `fastboot -w` jest **obowiązkowe** przy zmianie systemu (stare `/data` z
  Androida 13 Lenovo potrafi zawiesić GSI na logo).
* vbmeta z `flags=3` musi być wgrany **przed** pierwszym bootem nowego systemu.
* Na GSI **nie ma rollbacku** — powrót to pełny stock przez LMSA (patrz §6).

## 5. Pierwszy boot

Może potrwać **5–15 minut** (dexopt + idmap2 na GSI). Ekran może mrugnąć kilka razy.
Nie przerywaj.

Po bootcie sprawdź:

```bash
adb shell getprop ro.mysticalos.edition      # aosp17-microg
adb shell getprop ro.build.version.sdk       # 37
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
