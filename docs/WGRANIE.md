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

### 4a. Obraz ≤ obecny `system_a` (3 437 420 544 B) — najprostsza droga

```bash
adb reboot fastboot                  # FastbootD, NIE bootloader
fastboot devices
fastboot flash system system.img
fastboot reboot
```

### 4b. Obraz większy niż `system_a` — trzeba zmienić rozmiar partycji

W grupie `main_a` jest **2,79 GB** wolnego (zmierzone), więc większy obraz da się
zmieścić, ale fastboot nie zrobi tego sam:

```bash
adb reboot fastboot

# 1) usuń partycję logiczną (dane slotu A i tak nadpisujemy)
fastboot delete-logical-partition system_a

# 2) utwórz ją od nowa, dokładnie w rozmiarze obrazu
fastboot create-logical-partition system_a 3437420544     # rozmiar w bajtach

# 3) wgraj
fastboot flash system system.img
fastboot reboot
```

Rozmiar policzysz tak: `python3 -m kx build ... ` wypisuje go w raporcie
`work/reports/package.json` (`systemSize`). **Nie** podawaj rozmiaru większego
niż plik — reszta zostanie zerami i system może nie wstać.

### 4c. Slot B (jeśli nie chcesz ruszać slotu A)

Slot B ma zajęte tylko ~139 MB `system_b`, więc tam jest dużo miejsca:

```bash
fastboot --set-active=b        # UWAGA: bez działającego systemu na B zostaniesz bez bootu
```

Bezpieczniej: zostaw slot A, a na B eksperymentuj przez **DSU**
(DSU Sideloader + obraz systemu).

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
