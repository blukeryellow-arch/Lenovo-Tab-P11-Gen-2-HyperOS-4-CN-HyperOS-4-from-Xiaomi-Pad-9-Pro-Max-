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

## Skąd wziąć bazę (A13, bez GMS) i zasoby wyglądu (A17)

Dwie różne rzeczy, dwa różne źródła:

| Co | Skąd | Jak |
|---|---|---|
| **baza** — GSI Android 13 (API 33) bez GMS | AOSP CI, gałąź `aosp-android13-gsi` | `aosp_arm64-img-<build>.zip` |
| **zasoby wyglądu** — tapety/dźwięki AOSP | ten sam build CI | `aosp_arm64-apps-<build>.zip` |
| czcionki / bootanimacja A17 | dowolny obraz AOSP 17 (ZIP `-img-` lub katalog) | `--assets-from` |

Strona *GSI releases* Google serwuje **wyłącznie** warianty `gsi_gms_*`, objęte
licencją „do testów aplikacji”. Dlatego baza idzie z CI:

```bash
python3 -m kx gsi --where 33        # numer builda + gotowe polecenia
python3 -m kx build --gsi-url ci:<build> --assets-from ci:<build>@assets
```

`--assets-from` przyjmuje plik ZIP, katalog albo URL/`ci:` — jeśli brakuje
miejsca, wystarczy sam artefakt `-apps-` (33 MB) zamiast całego obrazu.

## Wersje microG

`kx microg` bierze najnowsze wydania z:

* `microg/GmsCore` → `com.google.android.gms` (wariant `-hw` preferowany)
* `microg/GsfProxy` → `com.google.android.gsf`
* `microg/FakeStore` → `com.android.vending`

Każdy plik jest weryfikowany: SHA256 trafia do raportu, a `package` z manifestu
musi się zgadzać — podmieniony plik zostanie odrzucony.
