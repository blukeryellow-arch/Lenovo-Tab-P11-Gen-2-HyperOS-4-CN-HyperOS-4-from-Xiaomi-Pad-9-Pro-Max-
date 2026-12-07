# microG — co robi, a czego nie zrobi

## Dlaczego `priv-app`, a nie „po prostu zainstaluj APK”

`GmsCore` potrzebuje uprawnień `signature|privileged` (`READ_GSERVICES`,
`ACCESS_LOCATION_EXTRA_COMMANDS`, `UPDATE_APP_OPS_STATS`…). Dostaje je **tylko**
gdy APK leży na obrazie systemu **i** jest wymieniony w allowliście
`/system/etc/permissions/privapp-permissions-*.xml`.

`kx microg` generuje tę allowlistę **z prawdziwego `AndroidManifest.xml`** każdego
APK (parser AXML w `kx/axml.py`) — więc lista jest kompletna, a nie przepisana
z tutoriala. Test `tests/test_microg.py` sprawdza, że każde uprawnienie z
manifestu trafia do XML.

Do tego `etc/default-permissions/microg-permissions.xml` nadaje uprawnienia
runtime (lokalizacja, telefon, SMS) bez klikania w okienka — tak robią ROM-y
z wbudowanym microG.

## Czego **nie** ma: signature spoofing

Stockowe AOSP nie pozwala aplikacji udawać podpisu innej aplikacji. Bez tego:

* ✅ działa: lokalizacja sieciowa (UnifiedNlp), rozpoznawanie mowy online,
  powiadomienia push przez microG, konta Google jako konto systemowe
* ❌ nie działa: aplikacje, które sprawdzają podpis Google Play Services
  (np. część banków, Google Maps wymagające GMS)

Pełny spoofing wymaga **łatki frameworka** (`frameworks/base` + `PackageManager`
lub `haystack`). W tym repo nie ma źródła, więc nie da się tego zrobić w tym
pipeline. To jest świadoma granica, opisana też w `docs/DECYZJE.md`.

## Skąd wziąć GSI Android 17 bez GMS

Google publikuje dwa warianty GSI na każde wydanie Androida 17:

| wariant | plik | GMS |
|---|---|---|
| czysty AOSP | `*_gsi_arm64-*` | **nie** ← tego używamy |
| z GMS | `*_gsi_gms_arm64-*` | tak (niepotrzebne, i tak usuwamy) |

Strona: `developer.android.com/about/versions/17/gsi-release-notes`
Wybierz **arm64, wariant bez GMS**, stabilny build (API 37).

Wrzuć ZIP do `kx build --gsi plik.zip` albo podaj `--gsi-url` w CI.

## Wersje microG

`kx microg` bierze najnowsze wydania z:

* `microg/GmsCore` → `com.google.android.gms` (wariant `-hw` preferowany)
* `microg/GsfProxy` → `com.google.android.gsf`
* `microg/FakeStore` → `com.android.vending`

Każdy plik jest weryfikowany: SHA256 trafia do raportu, a `package` z manifestu
musi się zgadzać — podmieniony plik zostanie odrzucony.
