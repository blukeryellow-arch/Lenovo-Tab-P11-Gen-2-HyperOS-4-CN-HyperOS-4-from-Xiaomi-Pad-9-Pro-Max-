# Baza Android 13, wygląd Android 17

Decyzja: **framework = Android 13 (API 33)**, bo to dokładnie ten API, na którym
Ten tablet został zbudowany (`ro.build.version.sdk=33`, vendor API 31).
Wygląd bierzemy z Android 17 — ale **tylko to, co da się przenieść jako plik**.

## Dlaczego nie „AOSP 17 z podmienionym numerkiem”

Framework Androida 17 woła klasy i API, których w systemie API 33 nie ma
(`SDK_INT` w kodzie, nowe usługi systemowe, zmieniony `SystemUI`).
Podmiana `ro.build.version.sdk=37` na bazie API 33 daje dokładnie jedno:
`NoSuchMethodError` w `system_server` i bootloop. W poprzednich wersjach
MysticalOS (v37/v38) ten sam problem obchodzono, patchując binarnie `minSdk`
w launcherze Xiaomi — to leczenie objawu.

Dlatego tu **numerki zostają prawdziwe**, a wygląd jest prawdziwy.

## Co przenosimy i jak

| Element | Źródło | Metoda | Autentyczność |
|---|---|---|---|
| Czcionki (Roboto Flex) | `system/fonts/` z obrazu AOSP 17 | kopiowanie plików + wpis w `fonts.xml` | **1:1**, jeśli plik jest w A17 |
| Bootanimacja | `system/media/bootanimation.zip` z A17 | kopiowanie (po walidacji) albo generowanie | 1:1 albo własna, AOSP-owa |
| Dźwięki UI | `system/media/audio/ui/*.ogg` | kopiowanie z białej listy | **1:1** |
| Tapety | `system/media/wallpaper/` | kopiowanie | **1:1** |
| Kolory / promienie / typografia | — | nakładka **RRO** (`overlay/`) | *stylizacja*, nie kopia |
| Ikony, kształty ikon | — | RRO + `config_iconMask` | stylizacja |

Granica jest jasna: **pliki są prawdziwe, wygląd frameworka jest przybliżony**
i tak jest opisany w raportach i w `docs/DECYZJE.md`.

## Czego nie przenosimy (i dlaczego)

* `SystemUI.apk`, `Settings.apk`, `Launcher3` z A17 — wymagają API 37, crash
* nowe usługi systemowe (`services.jar` z A17) — niezgodne z `framework.jar` A13
* HAL-e, jądro, vendor — zostają Lenovo (patrz `kx treble`)

## Użycie

```bash
# 0) skąd wziąć bazę BEZ GMS — strona Google serwuje tylko warianty z GMS
python3 -m kx gsi --where 33
#   https://ci.android.com/builds/branches/aosp-android13-gsi/grid
#   -> kolumna aosp_arm64 / userdebug -> aosp_arm64-img-<build>.zip
#   -> ten sam build: aosp_arm64-apps-<build>.zip (tapety/dźwięki AOSP na --assets-from)

# 1) baza: GSI Android 13 bez GMS (walidowane automatycznie)
python3 -m kx gsi aosp-arm64-13.zip --require-sdk 33

# 2) zasoby wyglądu: obraz AOSP 17 (może być ten sam ZIP, z którego bierzemy czcionki)
python3 -m kx build \
  --gsi aosp-arm64-13.zip \
  --assets-from aosp-arm64-17.zip \
  --base-sdk 33 \
  --work work
```

`kx` **odrzuci** GSI o API innym niż 33 (`GsiError: to GSI API 37 …`) oraz każdy
wariant z GMS. To nie jest upierdliwość — to jedyne zabezpieczenie przed
bootloopem, którego nie da się naprawić z ADB.

## Co robi etap `theme`

1. kopiuje czcionki i poprawia `fonts.xml` (rodzina `sans-serif`);
2. wstawia bootanimację z zasobów, jeśli przechodzi walidację (ZIP, `desc.txt`,
   klatki w `part0/`, `desc.txt` pierwszy w archiwum, bez kompresji);
3. jeśli animacja z zasobów jest zepsuta albo jej nie ma — **generuje własną**
   (AOSP-owy styl: miękki kwadrat w kolorze Material 3, 36 klatek);
4. kopiuje tylko znane dźwięki UI (po nazwie), tapety;
5. montuje nakładki RRO, jeśli dostarczysz skompilowane (`--overlays=DIR`);
6. **sprawdza, że `ro.build.version.sdk` w drzewie to nadal 33** i przerywa build,
   jeśli ktoś podmienił numerek.

## Weryfikacja

```bash
python3 -m pytest tests/test_theme.py tests/test_gsi.py -q    # 28 testów
python3 -m kx verify work/out                                  # po buildzie
```
