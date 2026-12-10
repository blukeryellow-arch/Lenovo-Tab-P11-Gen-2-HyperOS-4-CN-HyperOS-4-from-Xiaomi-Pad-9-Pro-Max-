# Skąd wziąć AOSP (5 źródeł, sprawdzone 2026-12-07)

Pytanie brzmiało: „znajdź skądinąd AOSP”. Odpowiedź ma dwie warstwy — **skąd**
i **czym to otworzyć**, bo poza Google CI prawie wszystko jest w formacie
`system-*.img.xz`, a nie ZIP.

## 1. Google CI (baza, wariant vanilla)

| | |
|---|---|
| Dashboard | <https://ci.android.com/builds/branches/aosp-android13-gsi/grid> |
| Artefakt | `aosp_arm64-img-<build>.zip` (~800 MB) |
| Zasoby wyglądu | `aosp_arm64-apps-<build>.zip` (~33 MB) |
| Skrót w `kx` | `--gsi-url ci:<build>` |

Sprawdzone w praktyce na buildzie `17127869` (2026-12-04): 804,5 MiB i
33,4 MiB, ten sam numer w obu nazwach.

## 2. Buildy społeczności (AOSP + poprawki TrebleDroid)

Tu jest **kod dokładnie z AOSP**, tylko spakowany i z łatkami na urządzenia.
Warianty `vanilla` = bez GMS.

| Nazwa w `kx` | Android | Plik | Rozmiar | Upstream |
|---|---|---|---|---|
| `a13-ponces` | 13 (API 33) | `aosp-arm64-ab-vanilla-13.0-20230919.img.xz` | 611,9 MiB | AOSP `android-13.0.0_r82` |
| `a14-ponces` | 14 (API 34) | `aosp-arm64-ab-vanilla-14.0-20240816.img.xz` | 789,9 MiB | AOSP android-14 |
| `a16-trebledroid` | 16 (API 36) | `system-td-arm64-vanilla.img.xz` | 738,5 MiB | TrebleDroid CI 2025-06-17 |

Repozytoria: `ponces/treble_aosp` (opis: „Script and patches for building
TrebleDroid AOSP"), `TrebleDroid/treble_experimentations`, oraz oryginał
`phhusson/treble_experimentations` (jego ostatnie publiczne wydanie to **v416,
listopad 2022** — czyli Android 12; dla A13 jest bezużyteczne, o czym łatwo
zapomnieć, bo linki do niego krążą po forach).

**Dlaczego PIN, a nie „latest”:** `kx` ma zaszyte konkretne tagi. Zmiana builda
w trakcie = inna baza niż ta, którą już wgrałeś. Aktualizacja ma być świadomą
decyzją, nie efektem „a może nowsze”.

```bash
python3 -m kx gsi --sources 33          # co jest zapisane dla A13
python3 -m kx gsi a13-ponces --require-sdk 33
python3 -m kx build --gsi-url a13-ponces --base-sdk 33
```

## 3. Co ten sandbox realnie potrafi pobrać (ważne dla CI)

Sprawdzone `curl`-em, nie zgadywane:

| Host | Wynik |
|---|---|
| `api.github.com`, `github.com`, `codeload.github.com` | ✅ działa |
| `release-assets.githubusercontent.com` (pliki z Releases) | ❌ `SSL_ERROR_SYSCALL` |
| `objects.githubusercontent.com` | ❌ brak połączenia |
| `dl.google.com`, `ci.android.com` | ❌ poza listą dozwolonych hostów |

Wniosek: **w tym środowisku nie da się pobrać ani obrazu Google, ani obrazu
z GitHub Releases**. Dlatego pipeline ma dwie ścieżki:

* **lokalnie/Termux** — `--gsi-url` z dowolnym z powyższych źródeł,
* **CI (GitHub Actions)** — runner ma normalny internet, więc `ci:<build>` i
  `a13-ponces` działają tam bez zmian.

## 4. Czym to otworzyć (nowe w `kx`)

Wcześniej `kx gsi` przyjmował **tylko ZIP** — czyli buildy społeczności były
niedostępne mimo poprawnego pobrania. Teraz obsługiwane są trzy warstwy:

| Warstwa | Co robi | Moduł |
|---|---|---|
| kompresja | `.xz`, `.gz`, `.bz2` → goły obraz, strumieniowo | `img.decompress()` |
| sparse | Android sparse ↔ raw | `img.unsparse()` / `to_sparse()` |
| system plików | **ext4 bez mount, bez roota, bez e2fsprogs** | `img.ext4_extract()` |

Czytnik ext4 obsługuje extent tree (z drzewami wielopoziomowymi), klasyczne
bloki pośrednie, „fast symlinks”, pliki sparse i 64-bitowe rozmiary. Nie jest
ogólnym narzędziem — ma pokryć `system` z GSI i tyle.

**Dowód, nie deklaracja:** test buduje prawdziwy ext4 przez `mke2fs`, wkłada
5 MB plik, symlink i APK, a potem porównuje bajt w bajt. `debugfs` jest
wywoływany tylko wtedy, gdy czysty Python odmówi (np. erofs — wtedy komunikat
mówi wprost: „potrzebny mount albo dump.erofs”).

> Erofs: obraz `system` na TB350FU jest erofs, ale **GSI, który wgrywamy**, jest
> ext4 w każdym z powyższych źródeł. Erofs dotyczy partycji stockowej, nie bazy.

## 5. Czego NIE ma na tej liście i dlaczego

* **PhoenixOS / Bliss / inne „AOSP-like”** — to nie AOSP, tylko forki z własnym
  frameworkiem; nie pasują do kryterium „framework 100% AOSP”.
* **LineageOS GSI** — nie istnieje oficjalnie; buildy społeczności są
  niedeterministyczne i zwykle mają własne dodatki.
* **`gsi_gms_*`** z każdego źródła — zawierają GMS, więc `require_sdk()` je
  odrzuci, zanim cokolwiek trafi do obrazu.
