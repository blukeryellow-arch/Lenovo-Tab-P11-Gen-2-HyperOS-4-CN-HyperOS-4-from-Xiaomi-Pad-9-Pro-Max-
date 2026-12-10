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

## 4. Boot SDK 37 na vendorze 31 — **to nie ryzyko, tylko definicja Treble**

Wcześniej napisałem, że to „największe ryzyko projektu”. **To było błędne.**
Treble istnieje dokładnie po to, żeby nowszy system działał na starszym vendorze:

* **VNDK jest częścią obrazu systemu**, nie vendora. Wymiana GSI wymienia VNDK.
  `ro.vndk.version=31` opisuje *vendor*, a nie limit systemu.
* **Granica to LLNDK + wersjonowane HAL-e + VINTF**, nie numer SDK vendora.
  Aktualizacja Androida w GSI jest normalną, wspieraną ścieżką (tak działają
  Android 14/15/16 na urządzeniach z Androidem 12/13).
* Wymóg AOSP to **kernel ≥ 5.4** i **vendor API ≥ 26**. Ten tablet ma
  **kernel 5.10.209**, **vendor API 31**. Oba warunki spełnione.

Zamiast przekonywać się nawzajem, policz to na swoich danych:
`python3 -m kx treble` — czyta prawdziwy inwentarz HAL z Twojego bugreportu
(`tests/fixtures/tb350fu_lshal.txt`, 96 interfejsów, 35 vendora) **oraz** Twoją
sekcję `[vendor]` z `ld.config.txt`. Google podaje jednoznaczne kryterium:
`namespace.default.isolated = true` ⇒ „dowolna wersja GSI nowsza niż system na
urządzeniu”. U Ciebie jest `true`, więc cross-version jest **udokumentowane**,
nie zgadywane.

Werdykt: **TAK — GSI nowsze niż A13 wstałoby.** Mimo to projekt **celowo stoi na
bazie API 33** (patrz §8): wygląd A17 jest z plików, nie z numerka SDK. Poniższa
tabela opisuje, co by zabolało przy przejściu na wyższe API — przydaje się, gdy
kiedyś zechcesz podnieść bazę:

| Element | Status na Twoim tablecie |
|---|---|
| kernel 5.10.209 (wymóg ≥ 5.4) | ✅ spełniony |
| vendor API 31 (wymóg ≥ 26) | ✅ spełniony |
| HWC 2.1/2.2/2.3 + `composer_ext` MediaTeka | ⚠️ 2.1 usunięty z frameworka w API 35, ale 2.2/2.3 zostają |
| audio HIDL 7.0 + effect 7.0 + `vendor.dolby` | ⚠️ 7.0 wycofany w API 34; treble_shim/NNAPI nie dotyczy, dźwięk zwykle działa, Dolby nie |
| sensors 2.0, health 2.0/2.1, gatekeeper, drm 1.4 (Widevine) | ✅ są, wersje zgodne |
| bluetooth HCI 1.0/1.1 | ⚠️ AIDL od API 33; BT zadziała przez shim, ale bez nowych funkcji |
| `vendor.mediatek.hardware.pq@2.0–2.15` | ⚠️ GSI tego nie wywoła → brak profili obrazu MediaTeka (jasność działa) |
| `vendor.lenovo.hardware.{touchscreen,battery,factory,misc,performance}` | ✅ zostają w vendorze, GSI ich nie potrzebuje do bootu |
| page size | 4 KiB → **wybierz GSI arm64, nie wariant 16 KiB** |

## 5. Co naprawdę wymaga testu — ❓

| Założenie | Ryzyko | Jak sprawdzimy |
| 120 Hz na AOSP | średnie: GSI może wystartować na 60 Hz | `dumpsys display` → ustawienia (docs/TUNING.md) |
| Dolby Atmos / 4 głośniki | strojenie żyje w vendorze Lenovo | porównanie dźwięku; nie da się „przenieść” bez libs Lenovo |
| Rysik Precision Pen 2 | działa jako wskaźnik, przyciski wymagają komponentów Lenovo | test w notatkach |
| Widevine L1 | custom ROM zwykle L3 | `drm_info` |
| microG bez signature spoofing | część aplikacji odrzuci microG (patrz `docs/MICROG.md`) | test zalogowania w aplikacji |

## 6. Czego świadomie NIE zrobiłem

* **Nie podmieniam `ro.build.version.sdk`** ani nie „udaję” wyższej wersji, żeby
  oszukać aplikacje. To jest dokładnie ten błąd, który w poprzednich wersjach
  MysticalOS (v37/v38) wymuszał patchowanie `minSdk` w launcherze. Tu SDK
  zostaje prawdziwe: **33**, bo takie ma stock i takie ma baza GSI.
* **Nie wstawiam APK-ów AOSP 17** (SystemUI, Settings, Launcher) — wymagają
  API 37 i wysypią się na API 33 (patrz `docs/BAZA-A13-WYGLAD-A17.md`).
* **Nie buduję `boot.img`** — nie mam źródła jądra MediaTeka dla mt8781.
  Zostaje jądro Lenovo 5.10 (AOSP nie wymaga nowszego jądra).
* **Nie zgaduję rozmiaru partycji** — bierze się z profilu urządzenia.

## 7. Jak sam to zweryfikujesz w 30 sekund

```bash
python3 -m kx treble                 # czy GSI wejdzie na ten vendor (HAL-e + kryterium Google)
python3 -m kx doctor                 # co jest w środowisku
python3 -m kx avb vbmeta.img         # Twój vbmeta: endian, flags, podpis
python3 -m kx gsi --where 33         # gdzie pobrać bazę BEZ GMS
python3 -m pytest tests/ -q          # 137 testów, w tym Twój vbmeta, HAL i bugreport
git log --oneline                    # historia zmian
```

## 8. Dlaczego baza to A13, choć Treble pozwala na więcej

Bo „wygląd jak AOSP 17” i „framework AOSP 17” to dwie różne rzeczy, a tylko
pierwsza jest bezpieczna:

* zasoby (czcionki, animacja, dźwięki, tapety) są **plikami** — działają na
  dowolnym API i można je skopiować 1:1;
* framework A17 to nowe klasy i usługi — na bazie A13 kończy się to
  `NoSuchMethodError` w `system_server` i bootloopem;
* dodatkowa korzyść: baza API 33 = **dokładnie ten API, na którym tablet
  wyszedł**, więc sterowniki, HAL-e i vendor Lenovo są w macierzystej wersji.

Numerki zostają prawdziwe, wygląd jest prawdziwy w granicach plików, a
stylizacja frameworka (kolory, promienie) jest **jawnie opisana jako
przybliżenie** — w raportach i w dokumentacji.
