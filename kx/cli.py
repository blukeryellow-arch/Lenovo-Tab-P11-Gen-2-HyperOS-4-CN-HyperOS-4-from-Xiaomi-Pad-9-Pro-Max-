"""Command line interface: `python3 -m kx <command>`."""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path

from . import (__version__, avb, debloat, gsi, img, lp, microg, pipeline, theme,
               treble, util, vndk_lite)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kx",
        description="Custom ROM toolkit: AOSP 17 + microG na Lenovo Tab P11 Gen 2 (TB350FU)",
    )
    parser.add_argument("--version", action="version",
                        version=f"kx {__version__} (AOSP 17 + microG, TB350FU)")
    parser.add_argument("-q", "--quiet", action="store_true", help="mniej komunikatów")
    sub = parser.add_subparsers(dest="command", required=True)

    # -- build ------------------------------------------------------------
    p_build = sub.add_parser("build", help="zbuduj obraz system.img + vbmeta (8 etapów)")
    p_build.add_argument("--gsi", help="lokalny ZIP GSI (np. aosp-arm64-exp-*.zip)")
    p_build.add_argument("--gsi-url",
                         help="URL ZIP GSI (pobrany do work/cache) albo skrót "
                              "ci:<build> z AOSP CI — patrz `kx gsi --where 33`")
    p_build.add_argument("--gms-dump", help="opcjonalny ZIP/IMG z GMS do wycięcia "
                                            "(weryfikuje listę usuwanych apek)")
    p_build.add_argument("--device", default="tb350fu", help="profil urządzenia")
    p_build.add_argument("--work", default="work", help="katalog roboczy")
    p_build.add_argument("--system-size", type=int, default=None,
                         help="rozmiar partycji system w bajtach; domyślnie z profilu "
                              "device/tb350fu.json (3 437 420 544 B = 6713712 sektorów)")
    p_build.add_argument("--version-id", default="1.0", help="wersja wydania")
    p_build.add_argument("--base-sdk", type=int, default=33,
                         help="API bazy (domyślnie 33 = Android 13); GSI o innym API zostanie odrzucone")
    p_build.add_argument("--allow-api-mismatch", action="store_true",
                         help="nie sprawdzaj API bazy (na własne ryzyko: bootloop/lag)")
    p_build.add_argument("--assets-from",
                         help="ZIP/katalog/URL albo ci:<build>@assets: stamtąd bierzemy "
                              "czcionki, bootanimację, dźwięki, tapety")
    p_build.add_argument("--no-theme", action="store_true", help="bez wyglądu AOSP 17")
    p_build.add_argument("--no-animation", action="store_true",
                         help="nie generuj bootanimacji, gdy brak zasobów")
    p_build.add_argument("--overlays", help="katalog ze skompilowanymi RRO (aapt2)")
    p_build.add_argument("--stages", default=",".join(pipeline.STAGES),
                         help="etapy do wykonania (domyślnie wszystkie)")
    p_build.add_argument("--microg-offline", help="katalog z GmsCore.apk/GsfProxy.apk/"
                                                  "FakeStore.apk (zamiast pobierania)")
    p_build.add_argument("--keep-removed", action="store_true",
                         help="usuń aple do .removed/ zamiast kasować")
    p_build.add_argument("--skip-debloat", action="store_true")
    p_build.add_argument("--prune-libs", action="store_true",
                         help="usuń osierocone biblioteki (ryzykowne, raport w reports/)")
    p_build.add_argument("--dry-run", action="store_true",
                         help="nie zapisuj zmian w drzewie (raport tylko)")

    # -- inspect super ----------------------------------------------------
    p_super = sub.add_parser("super", help="super.img: podgląd / rozpakowanie / złożenie")
    p_super.add_argument("image", nargs="?", help="super.img do odczytu")
    p_super.add_argument("--unpack", metavar="DIR", help="wypakuj partycje do DIR")
    p_super.add_argument("--json", action="store_true", help="wynik jako JSON")
    p_super.add_argument("--deep", action="store_true", help="policz SHA256 partycji")

    p_make = sub.add_parser("super-make", help="złóż super.img z obrazów partycji")
    p_make.add_argument("--out", required=True)
    p_make.add_argument("--size", type=int, required=True, help="rozmiar partycji super")
    p_make.add_argument("--add", action="append", default=[],
                        metavar="NAZWA=PLIK", help="partycja (można wielokrotnie)")
    p_make.add_argument("--group-max", type=int, default=None)

    # -- vbmeta -----------------------------------------------------------
    p_avb = sub.add_parser("avb", help="vbmeta: podgląd i wyłączanie weryfikacji")
    p_avb.add_argument("image", nargs="?", help="vbmeta.img")
    p_avb.add_argument("--patch", metavar="OUT", help="zapisz kopię z flags=3")
    p_avb.add_argument("--flags", type=int, default=3, help="nowa wartość flags")
    p_avb.add_argument("--json", action="store_true")

    # -- sparse -----------------------------------------------------------
    p_img = sub.add_parser("img", help="obrazy sparse <-> raw")
    p_img.add_argument("action", choices=["unsparse", "sparse", "info"])
    p_img.add_argument("src")
    p_img.add_argument("dst", nargs="?")

    # -- microg -----------------------------------------------------------
    p_mg = sub.add_parser("microg", help="microG: pobierz i pokaż co zostanie zainstalowane")
    p_mg.add_argument("--cache", default="work/cache/microg")
    p_mg.add_argument("--offline", help="katalog z lokalnymi APK")
    p_mg.add_argument("--install-to", help="drzewo systemu, do którego zainstalować")

    # -- debloat ----------------------------------------------------------
    p_db = sub.add_parser("debloat", help="pokaż/wykonaj usuwanie GMS na drzewie systemu")
    p_db.add_argument("tree", help="katalog drzewa systemu")
    p_db.add_argument("--apply", action="store_true", help="naprawdę usuń")
    p_db.add_argument("--keep", action="store_true", help="przenieś do .removed/")

    # -- libs -------------------------------------------------------------
    p_libs = sub.add_parser("libs", help="analiza zależności bibliotek (VNDK lite)")
    p_libs.add_argument("tree", help="katalog drzewa systemu")
    p_libs.add_argument("--vendor", help="katalog vendora (opcjonalnie)")
    p_libs.add_argument("--prune", action="store_true", help="usuń osierocone .so")
    p_libs.add_argument("--json", action="store_true")

    # -- verify -----------------------------------------------------------
    p_ver = sub.add_parser("verify", help="sprawdź artefakty (obraz, vbmeta, sumy)")
    p_ver.add_argument("path", help="katalog out/ albo pojedynczy plik")

    # -- gsi --------------------------------------------------------------
    p_gsi = sub.add_parser("gsi", help="co jest w GSI: API, GMS, czcionka, animacja")
    p_gsi.add_argument("zip", nargs="?",
                       help="archiwum GSI: plik, URL albo ci:<build> (niepotrzebne z --where)")
    p_gsi.add_argument("--work", default="work",
                       help="katalog cache dla zdalnych obrazów (domyślnie work)")
    p_gsi.add_argument("--json", action="store_true")
    p_gsi.add_argument("--require-sdk", type=int, help="kod wyjścia !=0, gdy API się nie zgadza")
    p_gsi.add_argument("--where", type=int, metavar="API",
                       help="nie sprawdzaj pliku, tylko pokaż skąd wziąć GSI bez GMS")
    p_gsi.add_argument("--sources", type=int, metavar="API", nargs="?", const=0,
                       help="lista zapisanych źródeł (AOSP CI + buildy społeczności)")

    # -- treble -----------------------------------------------------------
    p_tr = sub.add_parser("treble",
                          help="czy system SDK X wstanie na vendorze tego tabletu (rachunek Treble)")
    p_tr.add_argument("--target-api", type=int, default=33,
                      help="API systemu, o który pytamy (domyślnie 33 = baza projektu; "
                           "37 sprawdza hipotetyczne podniesienie bazy)")
    p_tr.add_argument("--lshal", help="plik z `lshal` (domyślnie fixture z bugreportu)")
    p_tr.add_argument("--ldconfig", help="ld.config.txt (kryterium cross-version Google)")
    p_tr.add_argument("--json", action="store_true")

    # -- doctor -----------------------------------------------------------
    p_assets = sub.add_parser(
        "assets", help="prawdziwe zasoby AOSP (czcionka, tapeta, dźwięki UI) z GitHuba")
    p_assets.add_argument("--out", default="a17-assets.zip", help="docelowy ZIP")
    p_assets.add_argument("--json", action="store_true", help="wypisz listę plików jako JSON")

    p_ci = sub.add_parser("ci-summary", help="podsumowanie budowy z work/ (dla CI)")
    p_ci.add_argument("--work", default="work", help="katalog roboczy")
    p_ci.add_argument("--format", choices=("gha", "md"), default="gha",
                      help="gha: ::notice:: dla GitHuba; md: markdown do pliku")

    p_doc = sub.add_parser("doctor", help="sprawdź środowisko i dostępność narzędzi")
    p_doc.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    util.set_quiet(getattr(args, "quiet", False))
    try:
        return _dispatch(args)
    except util.UnsafeError as exc:
        util.error(f"przerwano ze względów bezpieczeństwa: {exc}")
        return util.EXIT_UNSAFE
    except util.ToolError as exc:
        util.error(str(exc))
        return util.EXIT_MISSING_TOOL
    except (pipeline.PipelineError, lp.LpError, avb.AvbError, img.SparseError,
            microg.MicrogError, ValueError) as exc:
        util.error(str(exc))
        return util.EXIT_USER
    except KeyboardInterrupt:
        util.error("przerwane przez użytkownika")
        return 130
    except Exception:  # pragma: no cover - unexpected
        util.error("nieoczekiwany błąd:")
        traceback.print_exc()
        return 1


def ci_summary(work: Path, fmt: str = "gha") -> str:
    """Build summary for CI, without shell heredocs.

    GitHub's log/artifact storage is not reachable from every environment, but
    annotations (`::notice::`) come back through the API — that is what this
    emits. `md` is the same content for a file in the repo.
    """
    import json

    work = Path(work)
    sums_path, summary_path = work / "out" / "SHA256SUMS.json", work / "build-summary.json"
    lines: list[str] = []
    if sums_path.exists():
        sums = json.loads(sums_path.read_text(encoding="utf-8"))
        detail = " | ".join(f"{name}: {info['size']} B sha256 {info['sha256']}"
                            for name, info in sums.items())
        lines.append(f"::notice title=OBRAZ GOTOWY::{detail}")
        if fmt == "md":
            lines = ["# Obraz gotowy", "", "| plik | rozmiar | sha256 |", "|---|---|---|"]
            lines += [f"| `{n}` | {i['size']} B | `{i['sha256']}` |" for n, i in sums.items()]
    else:
        lines.append("::warning title=BRAK OBRAZU::work/out/SHA256SUMS.json nie istnieje")

    if summary_path.exists():
        s = json.loads(summary_path.read_text(encoding="utf-8"))
        stages = s.get("stages", {})
        pk = stages.get("package") or {}
        th = stages.get("theme") or {}
        mg = stages.get("microg") or {}
        info = (f"etapy={','.join(stages)} fs={pk.get('filesystem')} "
                f"czas={s.get('durationSeconds')}s "
                f"czcionki={len(th.get('fonts') or [])} "
                f"dzwieki={len(th.get('sounds') or [])} "
                f"tapety={len(th.get('wallpapers') or [])} "
                f"rro={len(th.get('overlays') or [])} "
                f"microg={len(mg.get('packages') or [])}"
                + (f" problemy={len(mg['problems'])}" if mg.get("problems") else ""))
        lines.append(f"::notice title=PODSUMOWANIE::{info}" if fmt == "gha"
                     else f"\n{info}")
        lines += ["", f"- {info}"]
        for name in ("fetch", "unpack", "tree", "debloat", "microg",
                     "identity", "theme", "package", "verify"):
            report = work / "reports" / f"{name}.json"
            if fmt == "md" and report.exists():
                lines += ["", f"## {name}", "", "```json",
                          report.read_text(encoding="utf-8")[:6000], "```"]
    return "\n".join(lines)


def _dispatch(args) -> int:
    command = args.command

    if command == "assets":
        entries = theme.fetch_aosp_assets(args.out)
        if args.json:
            import json
            print(json.dumps(entries, indent=2, ensure_ascii=False))
        else:
            for item in entries:
                print(f"  {item['size']:>9} B  {item['sha256'][:16]}…  {item['name']}")
            print(f"\n{len(entries)} plików -> {args.out}")
        return 0 if entries else util.EXIT_USER

    if command == "ci-summary":
        text = ci_summary(Path(args.work), args.format)
        print(text)
        return 0

    if command == "gsi":
        if args.sources is not None:
            print(gsi.sources_text(args.sources or None))
            return 0
        if args.where:
            if args.where not in gsi.CI_BRANCHES:
                util.warn(f"nie znam gałęzi CI dla API {args.where}; "
                          f"znane: {', '.join(str(k) for k in sorted(gsi.CI_BRANCHES))}")
            print(gsi.hint_text(args.where))
            return 0
        if not args.zip:
            util.error("podaj plik ZIP GSI albo użyj --where API")
            return util.EXIT_USER
        info = gsi.inspect(gsi.materialize(args.zip, Path(args.work) / "cache"))
        if args.json:
            import json
            print(json.dumps(info.to_dict(), indent=2, ensure_ascii=False))
        else:
            print(gsi.summary_text(info))
        if args.require_sdk:
            try:
                gsi.require_sdk(info, args.require_sdk)
            except gsi.GsiError as exc:
                util.error(str(exc))
                return util.EXIT_UNSAFE
            util.ok(f"API zgodne z wymaganym {args.require_sdk}")
        return 0

    if command == "treble":
        device = pipeline.load_device(getattr(args, "device", "tb350fu"))
        lshal_path = args.lshal or (pipeline.ROOT / "tests" / "fixtures" /
                                    "tb350fu_lshal.txt")
        entries = Path(lshal_path).read_text(encoding="utf-8").splitlines() \
            if Path(lshal_path).exists() else None
        ldconfig = args.ldconfig or (pipeline.ROOT / "tests" / "fixtures" /
                                     "tb350fu_ldconfig_vendor.txt")
        verdict = treble.check(device, entries, target_api=args.target_api,
                               ldconfig_path=ldconfig)
        base_sdk = device.get("verified", {}).get("sdk")
        if args.target_api != base_sdk:
            util.log(f"  (pytanie hipotetyczne: API {args.target_api}; projekt buduje "
                     f"bazę API {base_sdk} — patrz docs/DECYZJE.md §8)")
        if args.json:
            import json
            print(json.dumps(verdict.to_dict(), indent=2, ensure_ascii=False))
            return 0 if verdict.allowed else util.EXIT_USER
        print(treble.summary_text(verdict))
        print("\nprocedura wgrania (dokumentacja Google):")
        for note in treble.official_flash_notes():
            print(f"  • {note}")
        return 0 if verdict.allowed else util.EXIT_USER

    if command == "doctor":
        report = pipeline.toolchain_report()
        if args.json:
            import json
            print(json.dumps(report, indent=2))
            return 0
        util.step("środowisko")
        for name, info in report["tools"].items():
            mark = "\033[1;32m✓\033[0m" if info["path"] else "\033[1;33m·\033[0m"
            print(f"  {mark} {name:<18} {info['path'] or 'brak — ' + info['hint']}")
        print(f"  · python           {report['python']}")
        print(f"  · wbudowane:       sparse, super (liblp), avb, axml, microG")
        missing = [n for n, i in report["tools"].items() if not i["path"]]
        print(f"\n  brakuje {len(missing)} narzędzi; budowa bez mount wymaga debugfs.")
        return 0

    if command == "build":
        profile = pipeline.load_device(args.device)
        system_size = args.system_size or profile["partitions"]["system"]["sizeBytes"]
        plan = pipeline.Plan(
            work=Path(args.work),
            device=args.device,
            gsi_zip=Path(args.gsi) if args.gsi else None,
            gsi_url=args.gsi_url or "",
            gms_dump=Path(args.gms_dump) if args.gms_dump else None,
            system_size=system_size,
            version=args.version_id,
            keep_removed=args.keep_removed,
            skip_debloat=args.skip_debloat,
            offline_microg=Path(args.microg_offline) if args.microg_offline else None,
            dry_run=args.dry_run,
            base_sdk=args.base_sdk,
            allow_api_mismatch=args.allow_api_mismatch,
            theme=not args.no_theme,
            theme_assets=Path(args.assets_from) if args.assets_from else None,
            theme_animation=not args.no_animation,
            overlays_dir=Path(args.overlays) if args.overlays else None,
        )
        stages = tuple(s.strip() for s in args.stages.split(",") if s.strip())
        unknown = set(stages) - set(pipeline.STAGES)
        if unknown:
            raise ValueError(f"nieznane etapy: {', '.join(sorted(unknown))}")
        summary = pipeline.run(plan, stages)

        if args.prune_libs:
            util.step("libs: usuwanie osieroconych bibliotek")
            tree = plan.work / "system"
            report = vndk_lite.scan({"system": tree}, prune=True)
            util.log(vndk_lite.summary_text(report))
            util.write_json(plan.report_path("libs"), report.to_dict())

        util.step("gotowe")
        out = plan.out
        for path in sorted(out.glob("*")):
            if path.is_file():
                util.log(f"  {path.name:<24} {util.human(path.stat().st_size)}")
        util.log(f"\n  raporty: {plan.reports}")
        return 0

    if command == "super":
        if not args.image:
            raise ValueError("podaj super.img (albo użyj super-make)")
        if args.unpack:
            written = lp.unpack(args.image, args.unpack)
            for path in written:
                util.log(f"  {path.name:<20} {util.human(path.stat().st_size)}")
            return 0
        problems, report = lp.verify(args.image, deep=args.deep)
        if args.json:
            import json
            print(json.dumps({"problems": problems, "report": report}, indent=2))
            return 0 if not problems else util.EXIT_USER
        meta = lp.read_super(args.image)
        print(lp.tinyprint(meta))
        if problems:
            print()
            for problem in problems:
                util.error(problem)
            return util.EXIT_USER
        util.ok(f"super.img poprawny ({util.human(report['file_size'])})")
        return 0

    if command == "super-make":
        parts = []
        for spec in args.add:
            if "=" not in spec:
                raise ValueError(f"--add oczekuje NAZWA=PLIK, dostałem {spec!r}")
            name, path = spec.split("=", 1)
            parts.append(lp.BuildPartition(name, Path(path)))
        report = lp.build_super(args.out, parts, total_size=args.size,
                                group_max_size=args.group_max)
        util.ok(f"{args.out}: {util.human(report['used_bytes'])} zajęte, "
                f"{util.human(report['free_bytes'])} wolne")
        return 0

    if command == "avb":
        if args.patch:
            info = avb.patch_flags(args.image, args.flags, out=args.patch)
            print(avb.describe(info))
            util.ok(f"zapisano {args.patch} (flags={info.flags})")
            return 0
        info = avb.read(args.image)
        if args.json:
            import json
            print(json.dumps(info.to_dict(), indent=2))
            return 0
        print(avb.describe(info))
        problems = avb.verify(args.image)
        for problem in problems:
            util.warn(problem)
        return 0 if not problems else util.EXIT_USER

    if command == "img":
        if args.action == "info":
            print(f"{args.src}: {'sparse' if img.is_sparse(args.src) else 'raw'}")
            return 0
        if not args.dst:
            raise ValueError("podaj plik docelowy")
        if args.action == "unsparse":
            size = img.unsparse(args.src, args.dst)
            util.ok(f"{args.dst}: {util.human(size)}")
        else:
            chunks = img.to_sparse(args.src, args.dst)
            util.ok(f"{args.dst}: {chunks} chunków")
        return 0

    if command == "microg":
        packages = microg.fetch_all(args.cache, offline_dir=args.offline)
        print(microg.summary_text(packages))
        if args.install_to:
            report = microg.install(packages, args.install_to, device_sdk=37)
            problems = microg.verify(Path(args.install_to), packages)
            for problem in problems:
                util.warn(problem)
            util.ok(f"zainstalowane w {args.install_to} "
                    f"(allowlista: {report['privappXml']})")
            return 0 if not problems else util.EXIT_USER
        return 0

    if command == "debloat":
        findings = debloat.scan(args.tree)
        if not findings:
            util.ok("nic do usunięcia")
            return 0
        for item in sorted(findings, key=lambda r: -r.size):
            print(f"  {item.package:<44} {util.human(item.size):>10}  [{item.reason}]")
        total = sum(f.size for f in findings)
        print(f"\n  razem: {len(findings)} apek, {util.human(total)}")
        if args.apply:
            report = debloat.run(args.tree, keep_copy=args.keep)
            util.ok(f"usunięto {len(report.removed)} ({util.human(report.freed_bytes)})")
        else:
            util.log("  (podgląd — dodaj --apply, żeby usunąć)")
        return 0

    if command == "libs":
        tree = {"system": Path(args.tree)}
        if args.vendor:
            tree["vendor"] = Path(args.vendor)
        report = vndk_lite.scan(tree, prune=args.prune)
        if args.json:
            import json
            print(json.dumps(report.to_dict(), indent=2))
            return 0
        print(vndk_lite.summary_text(report))
        if report.missing:
            util.warn("BRAKUJĄCE biblioteki = bootloop. Dodaj je albo usuń zależność "
                      "(patrz raport JSON).")
            return util.EXIT_USER
        return 0

    if command == "verify":
        path = Path(args.path)
        problems = []
        if path.is_dir():
            for image in sorted(path.glob("*.img")):
                if avb.is_vbmeta(image):
                    problems += [f"{image.name}: {p}" for p in avb.verify(image)]
                    util.log(avb.describe(avb.read(image)))
                elif _read_super_safe(image):
                    sub, _ = lp.verify(image)
                    problems += [f"{image.name}: {p}" for p in sub]
                    util.log(f"{image.name}: super.img poprawny")
                else:
                    util.warn(f"{image.name}: ani vbmeta, ani super.img — pomijam")
            sums = path / "SHA256SUMS.txt"
            if sums.exists():
                util.ok("SHA256SUMS.txt obecny")
        else:
            if avb.is_vbmeta(path):
                problems += avb.verify(path)
                util.log(avb.describe(avb.read(path)))
            else:
                util.warn("nie rozpoznaję typu pliku (vbmeta? super?)")
        for problem in problems:
            util.error(problem)
        return 0 if not problems else util.EXIT_USER

    raise ValueError(f"nieznana komenda: {command}")
    return util.EXIT_USER


def _read_super_safe(path) -> bool:
    try:
        lp.read_super(path)
        return True
    except Exception:
        return False


if __name__ == "__main__":
    sys.exit(main())
