# Pobranie gotowego obrazu poza Actions

Po udanym buildzie workflow publikuje **publiczny GitHub Release** w repozytorium.
Nazwa tagu: `tb350fu-aosp13-microg-<run-id>`. To rozwiązuje problem, w którym
agent nie może pobrać artefaktu Actions (GitHub przekierowuje go do zablokowanego
blob storage). Każda część obrazu ma mniej niż 2 GB, limit pojedynczego assetu.

## Składanie

1. Otwórz GitHub → **Releases** w repo i wybierz najnowszy `tb350fu-aosp13-microg-*`.
2. Pobierz wszystkie `system.img.part-*`, `SHA256SUMS.txt` i
   `SHA256SUMS.parts.txt` do jednego katalogu. `vbmeta_flags3.img` może być
   dołączony, jeśli build miał wejściowy vbmeta stock; jeśli go nie ma, użyj
   swojego pliku vbmeta z flags=3 — build nie fabrykuje kluczy ani vbmeta.
3. Zweryfikuj części (Linux/macOS): `sha256sum -c SHA256SUMS.parts.txt`.
4. Połącz je w kolejności leksykograficznej:

   ```sh
   cat system.img.part-* > system.img
   sha256sum -c SHA256SUMS.txt
   ```

   W Windows PowerShell (bez wczytywania całego obrazu do RAM):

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

5. Porównaj SHA-256 z wpisem `system.img` w `SHA256SUMS.txt`.

**Uwaga:** to Android 13/API 33 z wyglądem inspirowanym AOSP 17, nie framework
Androida 17. Obraz zbudował CI; na fizycznym tablecie nie był flashowany ani
uruchomiony. Przeczytaj najpierw [`WGRANIE.md`](WGRANIE.md).
