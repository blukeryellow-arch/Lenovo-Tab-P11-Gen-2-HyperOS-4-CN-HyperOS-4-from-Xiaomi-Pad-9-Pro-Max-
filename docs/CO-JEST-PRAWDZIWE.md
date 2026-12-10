# Co w tym ROM-ie jest prawdziwe, a co jest robotą

Ten dokument istnieje, żeby nikt (łącznie ze mną) nie musiał zgadywać, które
elementy "wyglądu AOSP 17" są oryginalnymi plikami, a które są przybliżeniem.

## Baza: Android 13 / API 33 — naprawdę

* GSI: `aosp-arm64-ab-vanilla-13.0-20230919.img.xz`,
  641 619 764 B (611.9 MiB), AOSP `android-13.0.0_r82`, wariant vanilla (bez GMS).
  Suma sprawdzana przy pobraniu; build **pada**, jeśli API ≠ 33 albo w obrazie
  są pakiety Google (`gsi.require_sdk`).
* Framework to naprawdę API 33: `ro.build.version.sdk=33`, żadnego
  przestawiania numerków, żadnych APK-ów SystemUI/Settings/Launcher z nowszego
  Androida (te wymagają API 37 i wywracają się na `NoSuchMethodError`).
* Weryfikacja po zbudowaniu: `kx verify` sprawdza obraz, vbmeta i sumy.

## Pliki z AOSP — prawdziwe, bajt w bajt

Pobierane przez `api.github.com` (media type `raw`), bo `raw.githubusercontent.com`
i `release-assets.githubusercontent.com` są w tym środowisku nieosiągalne.
Zmierzone `sha256` z builda 48541325139:

| plik | rozmiar | źródło |
|---|---|---|
| `RobotoFlex[GRAD,XOPQ,XTRA,YOPQ,YTAS,YTDE,YTFI,YTLC,YTUC,opsz,slnt,wdth,wght].ttf` | 1 775 480 B | `googlefonts/roboto-flex` @main, licencja OFL-1.1 |
| `default_wallpaper.png` | 759 105 B | `aosp-mirror/platform_frameworks_base` @android16-release, `core/res/res/drawable-nodpi/` |
| 13 dźwięków UI (`Effect_Tick`, `Keypress*`, `Lock`, `Unlock`, `VideoRecord`, `ChargingStarted`, `LowBattery`, `Dock`, `Undock`) | 3 994–33 162 B | `.../data/sounds/effects/` @android16-release |

W obrazie: `system/fonts/RobotoFlex-Regular.ttf` (nazwa z osiami zmiennymi
zmieniona na tę, której szuka `fonts.xml`), `system/media/audio/ui/*.ogg`,
`system/media/wallpaper/default_wallpaper.png`.

Czego **nie** ma w AOSP-owym gicie i skąd to bierzemy:

* **Czcionki Roboto z samego AOSP** nie ma w mirorach (`data/fonts` ma tylko
  Droid Sans Fallback itd.) — używamy wydania Google Fonts (ten sam krój,
  ta sama licencja OFL).
* **`bootanimation.zip`** — generowany (`kx` rysuje klatki PNG); prawdziwej
  animacji AOSP nie ma w mirorach, a Google nie udostępnia jej jako pliku.
* **Nakładki RRO** (kolory, promienie, typografia) — **przybliżenie**, nie kopia
  zasobów Androida 17. Wartości są stylizacją Material 3 Expressive; uczciwie
  oznaczone w raporcie jako `approximation`.

## Czego świadomie nie robimy

* Nie podmieniamy SystemUI/Settings/Launcher na wersje z API 37 — to nie
  "wygląd", to bootloop.
* Nie kłamiemy w propsach (`ro.build.version.sdk` zostaje 33).
* Nie nazywamy nakładek "AOSP 17 resources" — to nasze wartości.

## Jak to sprawdzić samemu

```bash
python -m kx assets --out a17.zip        # pobierz i zobacz sumy plików AOSP
python -m kx gsi --sources 33            # lista baz bez GMS (API 33)
python -m kx build --gsi <obraz> --work work --base-sdk 33
```
