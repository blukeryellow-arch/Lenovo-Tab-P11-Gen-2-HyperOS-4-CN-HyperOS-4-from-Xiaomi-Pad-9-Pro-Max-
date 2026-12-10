# Pobranie gotowego obrazu poza Actions

Po udanym buildzie workflow publikuje publiczny GitHub Release. Nazwa tagu:
`tb350fu-aosp13-microg-<run-id>`. Gdy skompresowany obraz mieści się w limicie
pojedynczego assetu, release zawiera **jeden plik `system.img.xz`** — po
rozpakowaniu otrzymasz pełny `system.img`. W przeciwnym razie obraz jest w
częściach `system.img.part-*`. Sumy kontrolne są w `SHA256SUMS.download.txt`
i `SHA256SUMS.txt`.

## Wariant A: pojedynczy `system.img.xz` (preferowany)

Linux/macOS:

```sh
sha256sum -c SHA256SUMS.download.txt
xz -dk system.img.xz
sha256sum -c SHA256SUMS.txt
```

Windows: zweryfikuj plik według `SHA256SUMS.download.txt`, rozpakuj `system.img.xz`
programem 7-Zip i porównaj SHA-256 powstałego `system.img` z `SHA256SUMS.txt`.

## Wariant B: części

Jeśli release zawiera `system.img.part-*`, pobierz wszystkie części i pliki sum.

```sh
sha256sum -c SHA256SUMS.download.txt
cat system.img.part-* > system.img
sha256sum -c SHA256SUMS.txt
```

W Windows PowerShell (bez wczytywania obrazu do RAM):

```powershell
$out = [System.IO.File]::Open("system.img", [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
try {
  Get-ChildItem "system.img.part-*" | Sort-Object Name | ForEach-Object {
    $in = [System.IO.File]::OpenRead($_.FullName)
    try { $in.CopyTo($out) } finally { $in.Dispose() }
  }
} finally { $out.Dispose() }
Get-FileHash .\system.img -Algorithm SHA256
```

## vbmeta i bezpieczeństwo

`vbmeta_flags3.img` pojawi się w release tylko wtedy, gdy build otrzymał
stockowe vbmeta jako wejście. Jeśli pliku nie ma, użyj swojego sprawdzonego
vbmeta z flags=3 — build nie fabrykuje kluczy ani vbmeta.

To Android 13/API 33 z wyglądem inspirowanym AOSP 17, nie framework Androida 17.
Obraz zbudował CI; nie był flashowany ani uruchomiony na fizycznym tablecie.
Przed instalacją przeczytaj [`WGRANIE.md`](WGRANIE.md).
