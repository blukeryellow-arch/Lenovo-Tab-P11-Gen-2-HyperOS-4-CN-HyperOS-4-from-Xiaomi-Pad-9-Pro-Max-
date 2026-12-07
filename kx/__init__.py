"""kx — zestaw narzędzi do budowy custom ROM-a (AOSP 17 + microG) na Lenovo TB350FU.

Moduły:
    lp          partycje logiczne (super.img) — odczyt, budowa, weryfikacja
    img         obrazy sparse <-> raw
    avb         vbmeta / AVB 2.0 — odczyt i wyłączanie weryfikacji
    props       build.prop — czytanie, patchowanie, walidacja
    axml        binarny AndroidManifest.xml
    elf         minimalny czytnik ELF arm64
    vndk_lite   graf zależności bibliotek, wykrywanie braków i sierot
    microg      pobieranie i instalacja microG do priv-app
    debloat     usuwanie GMS i telemetrii wg profilu
    pipeline    osiem etapów budowy, każdy z raportem JSON
    cli         interfejs wiersza poleceń
"""

__version__ = "1.0.0"
__all__ = ["util", "lp", "img", "avb", "props", "axml", "elf", "vndk_lite",
           "microg", "debloat", "pipeline", "cli"]
