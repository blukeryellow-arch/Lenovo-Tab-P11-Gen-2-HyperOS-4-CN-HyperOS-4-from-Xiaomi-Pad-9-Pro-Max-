# MysticalOS — AOSP 17 + microG na Lenovo Tab P11 Gen 2 (TB350FU)

Custom ROM bez GMS: **czysty AOSP 17 (API 37)** z wbudowanym **microG**, zbudowany
specjalnie pod `TB350FU` — Wi-Fi, Helio G99 (mt6789 / `ro.hardware=mt8781`).

> **Zanim wgrasz:** przeczytaj [`docs/DECYZJE.md`](docs/DECYZJE.md). Jest tam
> tabela „✅ zmierzone na Twoim tablecie / ❓ do sprawdzenia po pierwszym bootcie”.
> Nie obiecuję, że wszystko zadziała — obiecuję, że wiadomo, co jest sprawdzone.

---

## Co to jest

| | |
|---|---|
| Baza | GSI **AOSP 17 arm64, bez GMS** (Google, build `CP2A.*`, API 37) |
| Nakładka | microG: `GmsCore` + `GsfProxy` + `FakeStore` w `priv-app` + allowlisty uprawnień |
| Usunięte | GMS, Play Store, telemetria — wg profilu `device/tb350fu.json` |
| Zostaje | jądro Lenovo 5.10, `vendor`, `product`, `odm` — **nie ruszamy** |
| Partycja system | dokładnie **3 437 420 544 B** (6 713 712 sektorów z bugreportu), **erofs** |
| AVB | Twój stockowy vbmeta z `flags=3` (`--disable-verity --disable-verification`) |

Nie podmieniam `ro.build.version.sdk`. SDK zostaje **37**. Żadnego „udawania Androida 13”.

## Instalacja w skrócie

```bash
# 0) raz: odblokowany bootloader + vbmeta z flags=3 (Twoje pliki z Drive)
fastboot flash vbmeta        vbmeta-FLAGS3/vbmeta.img
fastboot flash vbmeta_system vbmeta-FLAGS3/vbmeta_system.img
fastboot flash vbmeta_vendor vbmeta-FLAGS3/vbmeta_vendor.img

# 1) obraz: wypakuj artefakt z Actions
unzip MysticalOS-AOSP17-microG-TB350FU.zip

# 2) fastbootd (nie bootloader!) — tylko partycje logiczne
adb reboot fastboot
fastboot flash system system.img
fastboot reboot
```

Szczegóły, w tym **zmiana rozmiaru partycji gdy obraz jest większy niż obecny
`system_a`** (`delete-logical-partition` + `create-logical-partition`),
rollback i diagnostyka bootloopu: [`docs/WGRANIE.md`](docs/WGRANIE.md).

## Zbudowanie samodzielnie

```bash
pip install pytest                        # opcjonalnie, do testów
python3 -m kx doctor                      # co jest w środowisku
python3 -m pytest tests/ -q               # 77 testów (super, avb, axml, microG, pipeline)

# potrzebny ZIP GSI Android 17 arm64 bez GMS (link w docs/MICROG.md)
python3 -m kx build \
  --gsi aosp-arm64-exp-CP2A.*-*.zip \
  --work work
```

Wynik: `work/out/system.img`, `work/out/vbmeta_flags3.img`, `work/out/SHA256SUMS.txt`
+ raporty JSON każdego etapu w `work/reports/`.

W CI: **Actions → „AOSP 17 + microG (TB350FU)” → Run workflow**, podaj `gsi_url`.
Artefakt: `MysticalOS-AOSP17-microG-TB350FU`.

## Narzędzia (`kx`)

Wszystko w Pythonie, bez zależności — działa też w Termuxie na samym tablecie.

| Komenda | Co robi |
|---|---|
| `kx treble` | **czy system SDK 37 wstanie na tym vendorze** — rachunek Treble z Twoich HAL |
| `kx doctor` | stan środowiska i brakujące narzędzia |
| `kx super img` | podgląd `super.img` (grupy, partycje, offsety) |
| `kx super --unpack DIR` | rozpakowanie partycji logicznych (odpowiednik `lpunpack`) |
| `kx super-make` | złożenie `super.img` (odpowiednik `lpmake`) |
| `kx avb img` | vbmeta: endian, algorytm, `flags`, podpis |
| `kx avb img --patch OUT` | wyłączenie weryfikacji (`flags=3`) na offsecie 120 |
| `kx img sparse/unsparse` | konwersja obrazów sparse ↔ raw |
| `kx microg` | pobranie i podgląd pakietów microG |
| `kx debloat TREE` | co zostanie usunięte (GMS/telemetria) |
| `kx libs TREE` | graf zależności `.so`: braki = bootloop, sieroty = miejsce |
| `kx verify work/out` | kontrola artefaktów i sum |

## Struktura

```
kx/            biblioteki (lp, img, avb, props, axml, elf, vndk_lite, microg, debloat, pipeline)
device/        profile urządzeń — wartości zmierzone, nie zgadywane
tests/         77 testów; fixtures generują prawdziwe AXML bez plików binarnych w gicie
docs/          DECYZJE.md (co zweryfikowane), WGRANIE.md (instrukcja), MICROG.md
.github/       CI: testy + budowa + artefakty
```

## Stan projektu, uczciwie

* ✅ **Zweryfikowane na Twoich plikach:** rozmiary i layout `super`, rozmiar
  `system_a`, erofs, wersje SDK, endianness i offsety vbmeta (patch bit w bit
  zgodny z Twoim), lista GMS do wycięcia, tryby 120/60/30 Hz.
* ✅ **Zweryfikowane na prawdziwych plikach spoza projektu:** parser AXML (26 APK
  z korpusu androguard), parser AVB (big- i little-endian), round-trip sparse,
  budowa i odczyt `super.img` (format liblp v10).
* ✅ **Boot SDK 37 na vendorze 31 jest policzony, nie zgadywany:** kernel 5.10.209
  ≥ 5.4, vendor API 31 ≥ 26, VNDK w obrazie systemu, wszystkie wymagane HAL-e
  obecne (`python3 -m kx treble`). To jest właśnie definicja Treble.
* ❓ **Niesprawdzone, dopóki nie wstanie na tablecie:** 120 Hz, dźwięk/Dolby,
  zachowanie BT przez AIDL shim, rysik, Widevine, kompletność microG.

Nie zbudowałem tu finalnego `system.img`, bo wymaga on pobrania ~2 GB GSI z
`dl.google.com`, a to środowisko nie ma do niego dostępu. Pipeline robi to w CI
jedną komendą.
