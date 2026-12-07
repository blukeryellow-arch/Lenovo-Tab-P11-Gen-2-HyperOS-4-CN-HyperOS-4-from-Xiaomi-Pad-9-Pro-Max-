# Co mówi Google (i jak to wygląda u Ciebie)

Źródło: `developer.android.com/topic/generic-system-image` (wersja PL) oraz
`source.android.com/docs/core/tests/vts/gsi`. Poniżej **dosłowne kryteria** i wynik
sprawdzenia na Twoim tablecie.

## 1. Warunki wstępne GSI

| Wymóg Google | Twój tablet | Wynik |
|---|---|---|
| Odblokowany bootloader | do potwierdzenia po `fastboot flashing unlock` | ❓ |
| Pełna zgodność z Treble (`ro.treble.enabled`) | `true` (z bugreportu) | ✅ |
| Wprowadzony na rynek z Androidem 9+ (API 28+) | Android 12L, `first_api_level=31` | ✅ |

## 2. Cross-version (najważniejsze kryterium)

Google każe sprawdzić:

```bash
adb shell cat /system/etc/ld.config.version_identifier.txt | grep -A 20 "[vendor]"
```

i patrzeć na `namespace.default.isolated`:

* `true` → **„urządzenie w pełni obsługuje VNDK i może używać dowolnej wersji
  systemu GSI nowszej niż wersja systemu na urządzeniu”**
* `false` → tylko GSI tej samej wersji Androida

Twój plik `FS/linkerconfig/ld.config.txt` z bugreportu:

```
[vendor]
namespace.default.isolated = true
namespace.vndk.isolated = true
namespace.vndk.search.paths += /apex/com.android.vndk.v31/${LIB}
```

**Wynik: `true` → dozwolona GSI dowolnej nowszej wersji.** To domyka pytanie
„czy SDK 37 wstanie na vendorze 31” oficjalnym kryterium Google, nie moją opinią.
Sprawdzasz to u siebie: `python3 -m kx treble`.

## 3. Architektura

| Wymóg | Wartość | Wynik |
|---|---|---|
| ABI zgodne z GSI | `arm64-v8a` → obraz **arm64** | ✅ |
| Page size | 4 KiB → **nie** bierz wariantu 16 KiB | ✅ |

## 4. Procedura wgrania (dokładnie jak w dokumentacji)

```bash
fastboot reboot fastboot          # fastbootd; bootloader nie obsłuży partycji logicznych
fastboot erase system
fastboot flash system system.img
fastboot -w
fastboot reboot
```

Gdy pojawi się `Not enough space to resize partition`, Google podaje wprost:

```bash
fastboot delete-logical-partition product_a     # sufiks = aktywny slot
```

U Ciebie zwalnia to **2,48 GB** (`product_a`). Konsekwencja: `product` znika
i wraca dopiero z pełnym stockiem (LMSA). Pełna procedura: `docs/WGRANIE.md` §4.

## 5. Czego Google nie mówi, a jest krytyczne tutaj

* vbmeta z `flags=3` **przed** pierwszym bootem (inaczej AVB zatrzyma system).
* `fastboot -w` jest obowiązkowe przy zmianie systemu.
* Na GSI **nie ma rollbacku** — stock firmware musi być pobrany wcześniej.
* GSI z GMS są licencjonowane „wyłącznie do testów aplikacji” — dlatego budujemy
  na wariancie **AOSP bez GMS** i dokładamy microG.

## 6. Skąd wziąć GSI bez GMS (Google wskazuje AOSP CI, nie swoją stronę)

Strona *GSI releases* serwuje **tylko** warianty `gsi_gms_*` i pozwala ich użyć
wyłącznie do testowania aplikacji. Wariant bez GMS jest w Continuous Integration:

| Co | Gdzie |
|---|---|
| Dashboard gałęzi A13 (API 33) | <https://ci.android.com/builds/branches/aosp-android13-gsi/grid> |
| Obraz systemu | `aosp_arm64-img-<build>.zip` (~800 MB) |
| Zasoby wyglądu (tapety, dźwięki AOSP) | `aosp_arm64-apps-<build>.zip` (~33 MB) |
| Katalog artefaktów builda | `https://ci.android.com/builds/submitted/<build>/aosp_arm64-userdebug/latest/` |

Sprawdzone w praktyce: build `17127869` z 2026-12-04 ma w tym katalogu
`aosp_arm64-img-17127869.zip` (804,5 MiB) i `aosp_arm64-apps-17127869.zip`
(33,4 MiB) — ten sam numer w obu nazwach, więc baza i zasoby wyglądu pochodzą
z jednego, spójnego builda.

`kx` tłumaczy to na pełny URL sam:

```bash
python3 -m kx gsi --where 33                 # numer builda + gotowe polecenia
python3 -m kx gsi ci:17127869 --require-sdk 33
python3 -m kx build --gsi-url ci:17127869 --assets-from ci:17127869@assets
```

> Numer builda jest **przykładowy** — bierz najnowszy z dashboardu. `ci:<build>`
> to skrót, nie gwarancja, że ten konkretny build nadal leży na serwerze.
