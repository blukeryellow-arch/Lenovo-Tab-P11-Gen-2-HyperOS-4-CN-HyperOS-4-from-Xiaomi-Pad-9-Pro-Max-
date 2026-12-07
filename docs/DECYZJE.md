# Dopasowanie do TB350FU — co jest sprawdzone, a co nie

Ten plik jest odpowiedzią na pytanie „na pewno dopasowałeś wszystko pod ten tablet?”.
Zasada: **każde zdanie ma etykietę**. Nic, co jest założeniem, nie udaje faktu.

Legenda: ✅ zmierzone na Twoim urządzeniu · 🟡 wywnioskowane z dokumentacji · ❓ nieznane do czasu testu na sprzęcie

---

## 1. Dane urządzenia — ✅ zmierzone

Źródło: `bugreport_mysticalos_now (1).zip` (Drive), plik
`bugreport-TB350FU_EEA-TP1A.220624.014-2026-10-08-16-03-53.txt`.

| Fakt | Wartość | Gdzie w bugreportcie |
|---|---|---|
| Model | `TB350FU` | `ro.product.device` |
| Fingerprint | `Lenovo/TB350FU_EEA/TB350FU:13/TP1A.220624.014/S130714_250118_ROW` | `ro.build.fingerprint` |
| Android / SDK | 13 / **33** | `ro.build.version.sdk` |
| SDK vendora (VNDK) | **31** | `ro.vendor.build.version.sdk`, `ro.vndk.version` |
| Platforma | `mt6789`, `ro.hardware=mt8781` | props |
| Partycje dynamiczne | tak, Virtual A/B | `ro.build.ab_update`, `ro.boot.dynamic_partitions` |
| `super` | **9 663 676 416 B** | Block device table |
| Grupa `main_a` / `main_b` | **9 661 579 264 B** każda | Group table |
| `system_a` | **6 713 712 sektorów = 3 437 420 544 B** | Super partition layout |
| `product_a` | 2 482 688 000 B | idem |
| `vendor_a` | 916 123 648 B | idem |
| `system_b` (zajęty!) | 142 970 880 B | idem |
| Metadane liblp | wersja **10.2**, 3 sloty | Slot 1 |
| System plików | **erofs** (dm-* zajęte 100%) | mounts |
| Tryby ekranu | 120/60/30 Hz, domyślny 120 Hz | `displayManagerPolicy` |
| GMS obecne | `gms`, `vending`, `gsf`, `googlequicksearchbox`, `webview`, `deskclock`, `gm`, `apps.restore` | `package:` |

## 2. AVB — ✅ zmierzone i odtworzone bit w bit

Z `vbmeta-FLAGS3-TB350FU_S130714.zip` (Drive):

* vbmeta jest **big-endian** (Python `avbtool` Lenovo), `SHA256_RSA2048`, libavb 1.0
* `flags` leżą na **offsecie 120**; ustawienie `3` = `--disable-verity --disable-verification`
* mój `kx avb --patch` odtwarza Twoje trzy pliki **identycznie** (te same SHA256):
  `1f3956c1…`, `7c565434…`, `d15c3584…`

Był tu realny błąd: pierwsza wersja parsera czytała nagłówek jako little-endian
i „widziała” `flags=0` oraz śmieciowe rozmiary. Poprawione i pokryte testem.

## 3. Co poprawiłem w stosunku do tego, co napisałem wcześniej

| Wcześniej twierdziłem | Faktycznie | Skutek |
|---|---|---|
| system = **3 489 660 928 B** | **3 437 420 544 B** (6 713 712 × 512) | obraz o złym rozmiarze nie zmieściłby się / urwał |
| „zbudujemy jeden `super.img` i wgramy wszystko” | `product`/`vendor` muszą zostać Lenovo; wgrywamy **tylko `system`** przez fastbootd | tamta droga skończyłaby się brakiem bootu |
| „9,66 GB super = dużo miejsca” | wolne w grupie `main_a` to **2,79 GB**, a `system_b` już zajmuje 139 MB | za duży obraz trzeba najpierw `delete/create-logical-partition` |
| vbmeta „little-endian” | **big-endian** | łatanie nie w tym miejscu nagłówka |

## 4. Założenia, które nadal wymagają testu na sprzęcie — ❓

| Założenie | Ryzyko | Jak sprawdzimy |
|---|---|---|
| **GSI Android 17 (SDK 37) wystartuje na vendorze SDK 31** | **największe ryzyko projektu.** Google dopuszcza GSI nowsze niż vendor (VNDK jest w obrazie systemu), ale HAL-e MediaTeka bywają wrażliwe na wersję | pierwszy boot + `logcat` (docs/WGRANIE.md, sekcja „gdyby coś nie tak”) |
| 120 Hz na AOSP | GSI często startuje na 60 Hz | `dumpsys display` → `--refresh-rate` |
| Dolby Atmos / 4 głośniki | strojenie żyje w vendorze Lenovo | porównanie dźwięku; nie da się „przenieść” bez libs Lenovo |
| Rysik Precision Pen 2 | działa jako wskaźnik, przyciski wymagają komponentów Lenovo | test w notatkach |
| Widevine L1 | custom ROM zwykle L3 | `drm_info` |
| microG bez signature spoofing | część aplikacji odrzuci microG (patrz `docs/MICROG.md`) | test zalogowania w aplikacji |

## 5. Czego świadomie NIE zrobiłem

* **Nie podmieniam `ro.build.version.sdk`** ani nie „udaję” Androida 13, żeby
  oszukać aplikacje. To jest dokładnie ten błąd, który w poprzednich wersjach
  MysticalOS (v37/v38) wymuszał patchowanie `minSdk` w launcherze. Tu SDK
  zostaje prawdziwe (17/37).
* **Nie buduję `boot.img`** — nie mam źródła jądra MediaTeka dla mt8781.
  Zostaje jądro Lenovo 5.10 (działa z AOSP 17, bo AOSP nie wymaga nowego jądra).
* **Nie zgaduję rozmiaru partycji** — bierze się z profilu urządzenia.

## 6. Jak sam to zweryfikujesz w 30 sekund

```bash
python3 -m kx doctor                 # co jest w środowisku
python3 -m kx avb vbmeta.img         # Twój vbmeta: endian, flags, podpis
python3 -m pytest tests/ -q          # 62 testy, w tym Twoje vbmeta i bugreport
git log --oneline                     # historia zmian
```
