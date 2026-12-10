# MysticalOS — Android 13 pod maską, AOSP 17 na wierzchu (TB350FU)

**Framework = Android 13 (API 33)** — dokładnie ten API, na którym zbudowano ten
tablet. **Wygląd = AOSP 17** (czcionki, bootanimacja, dźwięki, tapety, nakładki
kolorów/kształtów). Bez GMS, z **microG**. Pod `TB350FU` — Wi-Fi, Helio G99
(mt6789 / `ro.hardware=mt8781`).

> **Zanim wgrasz:** przeczytaj [`docs/DECYZJE.md`](docs/DECYZJE.md). Jest tam
> tabela „✅ zmierzone na Twoim tablecie / ❓ do sprawdzenia po pierwszym bootcie”.
> Nie obiecuję, że wszystko zadziała — obiecuję, że wiadomo, co jest sprawdzone.

---

## Co to jest

| | |
|---|---|
| Baza | GSI **AOSP 13 arm64, bez GMS** (API 33) — walidowane przed budową |
| Wygląd | zasoby z obrazu AOSP 17: Roboto Flex, bootanimacja, dźwięki UI, tapety + RRO |
| Nakładka | microG: `GmsCore` + `GsfProxy` + `FakeStore` w `priv-app` + allowlisty uprawnień |
| Usunięte | GMS, Play Store, telemetria — wg profilu `device/tb350fu.json` |
| Zostaje | jądro Lenovo 5.10, `vendor`, `product`, `odm` — **nie ruszamy** |
| Partycja system | dokładnie **3 437 420 544 B** (6 713 712 sektorów z bugreportu), **erofs** |
| AVB | Twój stockowy vbmeta z `flags=3` (`--disable-verity --disable-verification`) |

Numerki zostają **prawdziwe**: `ro.build.version.sdk=33`. Podmiana na 37 na bazie
A13 to gwarantowany `NoSuchMethodError` w `system_server`. Wygląd bierzemy z plików,
nie z nagłówków — patrz [`docs/BAZA-A13-WYGLAD-A17.md`](docs/BAZA-A13-WYGLAD-A17.md).

**Root:** nie jest częścią obrazu (system jest tylko do odczytu). Magisk patchuje
**boot image**, którego `kx` nie buduje — instrukcja, warunki i ograniczenia:
[`docs/TUNING.md`](docs/TUNING.md#root).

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
fastboot erase system
fastboot flash system system.img
fastboot -w                 # bez tego stary /data = bootloop
fastboot reboot
```

Szczegóły, w tym **zmiana rozmiaru partycji gdy obraz jest większy niż obecny
`system_a`** (`delete-logical-partition` + `create-logical-partition`),
rollback i diagnostyka bootloopu: [`docs/WGRANIE.md`](docs/WGRANIE.md).

## Zbudowanie samodzielnie

```bash
pip install pytest                        # opcjonalnie, do testów
python3 -m kx doctor                      # co jest w środowisku
python3 -m pytest tests/ -q               # 150 testów (super, avb, axml, microG, pipeline, theme, GSI)

# skąd wziąć bazę — 5 źródeł, żadne nie wymaga strony Google z GMS
python3 -m kx gsi --sources 33            # zapisane buildy A13 (m.in. a13-ponces)
python3 -m kx gsi --where 33              # albo AOSP CI: gałąź aosp-android13-gsi

# brama: API musi być 33 i w obrazie nie może być GMS
# (przyjmuje .zip, .img, .img.xz, URL oraz nazwy źródeł)
python3 -m kx gsi a13-ponces --require-sdk 33

# budowa: baza + zasoby wyglądu
python3 -m kx build --gsi-url a13-ponces --base-sdk 33 --work work
# albo z Google CI, z zasobami z tego samego builda:
python3 -m kx build --gsi-url ci:17127869 --assets-from ci:17127869@assets --work work
```

Pełna lista źródeł, zmierzone blokady sieci i formaty: [`docs/POBIERANIE-AOSP.md`](docs/POBIERANIE-AOSP.md).

`17127869` to przykładowy, prawdziwy numer builda z gałęzi `aosp-android13-gsi`
(2026-12-04). Zawsze weź najnowszy z dashboardu — numer się zmienia.
Skrót `ci:<build>` działa też lokalnie: `kx` sam tłumaczy go na pełny URL
artefaktu, więc nie trzeba nic wklejać z przeglądarki.

Wynik: `work/out/system.img`, `work/out/vbmeta_flags3.img`, `work/out/SHA256SUMS.txt`
+ raporty JSON każdego etapu w `work/reports/`.

W CI: **Actions → „MysticalOS A13 + wygląd A17 + microG (TB350FU)” → Run workflow**,
podaj `gsi_url` (np. `ci:17127869`) i opcjonalnie `assets_url` (np. `ci:17127869@assets`).
Artefakt: `MysticalOS-AOSP17-microG-TB350FU`.

## Narzędzia (`kx`)

Wszystko w Pythonie, bez zależności — działa też w Termuxie na samym tablecie.

| Komenda | Co robi |
|---|---|
| `kx gsi` | co jest w GSI: API, GMS, czcionka; `--require-sdk 33` to twarda brama |
| `kx gsi --where 33` | gdzie pobrać GSI **bez GMS** (AOSP CI; strona Google ma tylko GMS) |
| `kx gsi --sources 33` | zapisane buildy A13, w tym społecznościowe (`.img.xz`) |
| `kx treble` | czy GSI wstanie na tym vendorze: HAL-e, VNDK + oficjalne kryterium Google |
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
| `kx treble --target-api 37` | hipotetyczne podniesienie bazy: co by zabolało (hal-e, VNDK) |

## Struktura

```
kx/            biblioteki (lp, img, avb, props, axml, elf, vndk_lite, microg, debloat, pipeline)
device/        profile urządzeń — wartości zmierzone, nie zgadywane
tests/         150 testów; fixtures generują prawdziwe AXML bez plików binarnych w gicie
docs/          DECYZJE.md, POBIERANIE-AOSP.md, OFICJALNE-WYMAGANIA-GSI.md,
               BAZA-A13-WYGLAD-A17.md,
               WGRANIE.md (instrukcja), MICROG.md, TUNING.md (w tym root)
.github/       CI: testy + budowa + artefakty
```

## Stan projektu, uczciwie

* ✅ **Zweryfikowane na Twoich plikach:** rozmiary i layout `super`, rozmiar
  `system_a`, erofs, wersje SDK, endianness i offsety vbmeta (patch bit w bit
  zgodny z Twoim), lista GMS do wycięcia, tryby 120/60/30 Hz.
* ✅ **Zweryfikowane na prawdziwych plikach spoza projektu:** parser AXML (26 APK
  z korpusu androguard), parser AVB (big- i little-endian), round-trip sparse,
  budowa i odczyt `super.img` (format liblp v10).
* ✅ **Wygląd A17 na bazie A13:** assets (czcionki/animacja/dźwięki/tapety) są
  kopiowane 1:1 z obrazu A17, stylizacja frameworka idzie przez RRO, a build
  **przerywa się**, jeśli w drzewie pojawi się SDK inny niż 33.
* ✅ **Cross-version potwierdzone oficjalnym kryterium Google:** Twój
  `ld.config.txt` ma w sekcji `[vendor]` `namespace.default.isolated = true`, co
  wg dokumentacji GSI oznacza „dowolną wersję GSI nowszą niż system na
  urządzeniu”. Dodatkowo kernel 5.10.209 ≥ 5.4, vendor API 31 ≥ 26, VNDK jako
  APEX `v31`, wszystkie wymagane HAL-e — `python3 -m kx treble`.
* ❓ **Niesprawdzone, dopóki nie wstanie na tablecie:** 120 Hz, dźwięk/Dolby,
  zachowanie BT przez AIDL shim, rysik, Widevine, kompletność microG.

Nie zbudowałem tu finalnego `system.img`, bo wymaga on pobrania ~2 GB GSI z
`dl.google.com`, a to środowisko nie ma do niego dostępu. Pipeline robi to w CI
jedną komendą.

## Co jest prawdziwe, a co przybliżone

Pełna lista plików, sum i źródeł: [`docs/CO-JEST-PRAWDZIWE.md`](docs/CO-JEST-PRAWDZIWE.md).
Skrót: baza to naprawdę API 33; czcionka Roboto Flex, tapeta i 13 dźwięków UI
pochodzą bajt w bajt z AOSP (GitHub API); animacja startowa jest generowana,
a nakładki kolorów są przybliżeniem, nie kopią zasobów AOSP 17.

Gotowy obraz można pobrać poza Actions z GitHub Releases; instrukcja składania i weryfikacji: [`docs/POBIERANIE-OBRAZU.md`](docs/POBIERANIE-OBRAZU.md).
