#!/usr/bin/env python3
import argparse
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatch
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Match JRE release
SOURCES = {
    8: ("https://github.com/corretto/corretto-8", "8f98a78b488611cdcea9c293d76c25bfd6582235"),
    17: ("https://github.com/openjdk/jdk17u", "10cd730a4aa5757078331249d69bca550f54253b"),
    21: ("https://github.com/openjdk/jdk21u", "f4b3a70fa1d7a03c1d1237f85300087d4a86babf"),
    25: ("https://github.com/openjdk/jdk25u", "58853f39377ea6168c4570327347294899d51f95"),
}
LIBFFI = ("https://github.com/libffi/libffi", "3d0ce1e6fcf19f853894862abcbac0ae78a7be60")

MIN_IOS = "14.0"


def run(cmd, **kw):
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def fetch(url, rev, dest):
    if (dest / ".git").exists():
        head = subprocess.run(["git", "-C", str(dest), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
        if head == rev:
            return
        shutil.rmtree(dest)
    run(["git", "init", "-q", dest])
    run(["git", "-C", dest, "fetch", "-q", "--depth", "1", url, rev])
    run(["git", "-C", dest, "checkout", "-q", "FETCH_HEAD"])


class Toolchain:
    def __init__(self):
        self.sdk = os.environ.get("SDKPATH")
        if sys.platform == "darwin":
            find = ["xcrun", "--sdk", "iphoneos"]
            self.sdk = self.sdk or subprocess.check_output(
                find + ["--show-sdk-path"], text=True).strip()
            self.cc = find + ["clang"]
            self.cxx = find + ["clang++"]
            self.link = []
        else:
            self.cc = ["clang"]
            self.cxx = ["clang++"]
            self.link = ["-fuse-ld=lld"]
        if not self.sdk:
            sys.exit("Set SDKPATH to an iPhoneOS SDK")
        self.flags = ["-target", f"arm64-apple-ios{MIN_IOS}", "-isysroot", self.sdk]


def loop_flags(tc):
    flags = ["-fno-vectorize", "-fno-slp-vectorize"]
    for name in ("tail-dup-pred-size", "tail-dup-succ-size"):
        extra = ["-mllvm", f"-{name}=5000"]
        res = subprocess.run([*tc.cxx, *tc.flags, *extra, "-x", "c++", "-c", os.devnull, "-o", os.devnull],
                             capture_output=True)
        if res.returncode == 0:
            flags += extra
    print("Interpreter flags:", *flags)
    return flags


def compile_all(tc, jobs, out, workers):
    failed = []

    def one(job):
        src, flags = job
        obj = out / (src.name + ".o")
        if len(failed) >= 10 or (obj.exists() and os.environ.get("REUSE")):
            return obj
        tool = tc.cxx if src.suffix == ".cpp" else tc.cc
        res = subprocess.run([*tool, *tc.flags, *flags, "-c", str(src), "-o", str(obj)],
                             capture_output=True, text=True)
        if res.returncode:
            failed.append((src, res.stderr))
        return obj

    out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(workers) as pool:
        objs = list(pool.map(one, jobs))
    for src, err in failed:
        lines = [l for l in err.splitlines() if "error" in l] or err.splitlines()
        print(f"FAILED {src}\n  " + "\n  ".join(lines[:8]))
    if failed:
        sys.exit(f"{len(failed)} files failed to compile")
    return objs


def build_ffi(tc, src, out, workers):
    inc = out / "include"
    inc.mkdir(parents=True, exist_ok=True)
    header = (src / "include/ffi.h.in").read_text()
    for key, value in {"VERSION": "3.4.6", "TARGET": "AARCH64", "HAVE_LONG_DOUBLE": "0",
                       "FFI_EXEC_TRAMPOLINE_TABLE": "1"}.items():
        header = header.replace(f"@{key}@", value)
    (inc / "ffi.h").write_text(header)
    shutil.copy(src / "src/aarch64/ffitarget.h", inc)
    (inc / "fficonfig.h").write_text("""
#define EH_FRAME_FLAGS "aw"
#define FFI_EXEC_TRAMPOLINE_TABLE 1
#define HAVE_ALLOCA_H 1
#define HAVE_MEMCPY 1
#define HAVE_INTTYPES_H 1
#define HAVE_STDINT_H 1
#define SIZEOF_DOUBLE 8
#define SIZEOF_SIZE_T 8
#define STDC_HEADERS 1
#ifdef LIBFFI_ASM
#define FFI_HIDDEN(name) .private_extern name
#else
#define FFI_HIDDEN __attribute__((visibility("hidden")))
#endif
""")
    flags = ["-O2", "-fvisibility=hidden", "-DHAVE_CONFIG_H", "-w",
             "-I", str(inc), "-I", str(src / "include"), "-I", str(src / "src/aarch64")]
    files = [src / "src" / f for f in
             ("prep_cif.c", "types.c", "closures.c", "tramp.c", "aarch64/ffi.c", "aarch64/sysv.S")]
    return inc, compile_all(tc, [(f, flags) for f in files], out / "obj", workers)


def edit(path, *subs):
    text = path.read_text()
    for pattern, repl in subs:
        text, n = re.subn(pattern, repl, text, flags=re.M)
        if not n:
            sys.exit(f"patch does not apply: {path}: {pattern}")
    path.write_text(text)


def patch(jdk, ver):
    run(["git", "-C", jdk, "checkout", "-q", "-f", "HEAD"])
    from patches import apply
    apply(jdk, ver, edit)


def gensrc(jdk, ver, out):
    shutil.rmtree(out, ignore_errors=True)
    hs = jdk / ("hotspot/src/share/vm" if ver == 8 else "src/hotspot/share")
    jvmti, jfr, tools = out / "jvmtifiles", out / "jfrfiles", out / "tools"
    for d in (jvmti, jfr, tools):
        d.mkdir(parents=True)
    java_home = os.environ.get("JAVA_HOME")
    java = f"{java_home}/bin/java" if java_home else "java"
    prims = hs / "prims"
    run([java + "c", "-nowarn", "-d", tools, prims / "jvmtiGen.java"])

    def xsl(name, xml, sheet, *params):
        args = [a for k, v in params for a in ("-PARAM", k, v)]
        run([java, "-cp", tools, "jvmtiGen", "-IN", xml, "-XSL", sheet, "-OUT", jvmti / name, *args])

    major = [] if ver == 8 else [("majorversion", str(ver))]
    xml = prims / "jvmti.xml"
    xsl("jvmtiEnter.cpp", xml, prims / "jvmtiEnter.xsl", *major, ("interface", "jvmti"))
    xsl("jvmtiEnterTrace.cpp", xml, prims / "jvmtiEnter.xsl", *major,
        ("interface", "jvmti"), ("trace", "Trace"))
    xsl("jvmtiEnv.hpp", xml, prims / "jvmtiHpp.xsl", *major)
    xsl("jvmti.h", xml, prims / "jvmtiH.xsl", *major)

    meta = [hs / "jfr/metadata/metadata.xml", hs / "jfr/metadata/metadata.xsd"]
    if ver == 8:
        interp = hs / "interpreter"
        xsl("bytecodeInterpreterWithChecks.cpp", interp / "bytecodeInterpreterWithChecks.xml",
            interp / "bytecodeInterpreterWithChecks.xsl")
        run([java, hs / "jfr/GenerateJfrFiles.java", *meta, jfr])
    else:
        run([java, jdk / "make/src/classes/build/tools/jfr/GenerateJfrFiles.java", "--mode", "headers",
             "--xml", meta[0], "--xsd", meta[1], "--output", jfr])


    if ver != 8:
        name = "classfile_constants.h"
        text = (jdk / f"src/java.base/share/native/include/{name}.template").read_text()
        (out / name).write_text(text.replace("@@VERSION_CLASSFILE_MAJOR@@", str(ver + 44))
                                .replace("@@VERSION_CLASSFILE_MINOR@@", "0"))


def version_flags(jdk, ver):
    if ver == 8:
        major, minor, build = ("25", "472", "b08")
        return [f'-DHOTSPOT_RELEASE_VERSION="{major}.{minor}-{build}"',
                '-DJRE_RELEASE_VERSION="1.8.0_472-b08"', '-DHOTSPOT_BUILD_TARGET="product"']
    conf = dict(re.findall(r"^DEFAULT_VERSION_(\w+)=([^\s#]*)",
                           (jdk / "make/conf/version-numbers.conf").read_text(), re.M))
    number = ".".join([conf["FEATURE"], conf["INTERIM"], conf["UPDATE"]])
    build = "0"
    text = f"{number}-internal+{build}-zero"
    ints = {k: conf[k] for k in ("FEATURE", "INTERIM", "UPDATE", "PATCH", "EXTRA1", "EXTRA2", "EXTRA3")}
    ints |= {"CLASSFILE_MAJOR": str(ver + 44), "CLASSFILE_MINOR": "0", "BUILD": build}
    strs = {"PRE": "internal", "OPT": "zero", "NUMBER": number, "STRING": text, "SHORT": f"{number}-internal",
            "SPECIFICATION": str(ver), "DATE": conf["DATE"]}
    return ([f"-DVERSION_{k}={v}" for k, v in ints.items()] +
            [f'-DVERSION_{k}="{v}"' for k, v in strs.items()] +
            ['-DVENDOR_VERSION_STRING=""', f'-DHOTSPOT_VERSION_STRING="{text}"', '-DDEBUG_LEVEL="release"',
             '-DHOTSPOT_BUILD_TIME="1970-01-01T00:00:00Z"', '-DCPU="aarch64"', '-DJVM_VARIANT="zero"'])


OFF = {
    "jvmci": "INCLUDE_JVMCI", "vm-structs": "INCLUDE_VM_STRUCTS", "zgc": "INCLUDE_ZGC",
    "epsilon": "INCLUDE_EPSILONGC", "shenandoah": "INCLUDE_SHENANDOAHGC", "jfr": "INCLUDE_JFR",
}


def sources(jdk, ver, gen):
    if ver == 8:
        hs = jdk / "hotspot/src"
        dirs = [hs / d for d in ("share/vm", "os/bsd/vm", "os/posix/vm", "cpu/zero/vm", "os_cpu/bsd_zero/vm")]
        skip_dirs = {"adlc", "c1", "opto", "shark", "libadt", "shenandoah", "jfr"}
        skip = ["c1_*", "c2_*", "runtime_*", "bcEscapeAnalyzer.cpp", "ciTypeFlow.cpp", "jsig.c",
                "jvmtiEnvRecommended.cpp", "jvmtiEnvStub.cpp", "vmStructs*"]
    else:
        hs = jdk / "src/hotspot"
        dirs = [hs / d for d in ("share", "os/bsd", "os/posix", "cpu/zero", "os_cpu/bsd_zero")]
        skip_dirs = {"adlc", "c1", "c2", "opto", "libadt", "jvmci", "epsilon", "shenandoah", "z", "x", "jfr"}
        skip = ["c1_*", "c2_*", "runtime_*", "templateInterpreter.cpp", "templateInterpreterGenerator.cpp",
                "bcEscapeAnalyzer.cpp", "ciTypeFlow.cpp", "args.cc", "vmStructs*", "jvmciCodeInstaller*", "compilerEvent.cpp"]
    files = {}
    for root in [*dirs, gen / "jvmtifiles", gen / "jfrfiles"]:
        for f in sorted(root.rglob("*")):
            if f.suffix not in (".cpp", ".c", ".S"):
                continue
            if skip_dirs & set(f.relative_to(root).parts[:-1]) or any(fnmatch(f.name, p) for p in skip):
                continue
            files[f.name] = f
    return dirs, list(files.values())


def jvm_flags(jdk, ver, dirs, gen, ffi_inc):
    flags = ["-O3", "-w", "-fPIC", "-pipe", "-fno-rtti", "-fno-exceptions", "-fvisibility=hidden",
             "-fno-strict-aliasing", "-fno-omit-frame-pointer", "-fwrapv", "-fno-delete-null-pointer-checks",
             "-gline-tables-only",
             "-DNDEBUG", "-DPRODUCT", "-DZERO", "-DCC_INTERP", "-D_LP64=1", "-DAARCH64", "-DVM_LITTLE_ENDIAN",
             "-D_ALLBSD_SOURCE", "-D_GNU_SOURCE", "-D_DARWIN_C_SOURCE", "-D_XOPEN_SOURCE",
             "-DMAC_OS_X_VERSION_MIN_REQUIRED=110000",
             "-D__STDC_FORMAT_MACROS", "-D__STDC_LIMIT_MACROS", "-D__STDC_CONSTANT_MACROS",
             "-DDONT_USE_PRECOMPILED_HEADER", '-DZERO_LIBARCH="aarch64"', '-DHOTSPOT_LIB_ARCH="aarch64"',
             '-DHOTSPOT_VM_DISTRO="OpenJDK"', '-DHOTSPOT_BUILD_USER="amethyst"',
             "-DTARGET_ARCH_zero"]
    flags += [f"-D{macro}=0" for macro in OFF.values()]
    inc = [*dirs, gen, gen / "jvmtifiles", gen / "jfrfiles", ffi_inc, HERE / "include"]
    if ver == 8:
        flags += ["-std=gnu++98", "-DTARGET_OS_FAMILY_bsd", "-DTARGET_ARCH_MODEL_zero", "-DTARGET_OS_ARCH_bsd_zero",
                  "-DTARGET_OS_ARCH_MODEL_bsd_zero", "-DTARGET_COMPILER_gcc",
                  "-Wno-c++11-narrowing", "-Wno-reserved-user-defined-literal"]
        inc.append(dirs[0] / "prims")
        inc.append(jdk / "hotspot/src/share/vm/precompiled")
    else:
        base = jdk / "src/java.base"
        flags += ["-std=c++14", "-DINCLUDE_SUFFIX_OS=_bsd", "-DINCLUDE_SUFFIX_CPU=_zero",
                  "-DINCLUDE_SUFFIX_COMPILER=_gcc", "-DTARGET_COMPILER_gcc", "-DLIBC=default"]
        inc += [dirs[0] / "precompiled", dirs[0] / "include", dirs[2] / "include",
                base / "share/native/include", base / "unix/native/include", base / "share/native/libjimage"]
    return flags + [a for d in inc for a in ("-I", str(d))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("version", type=int, choices=SOURCES)
    ap.add_argument("--out", type=Path, default=HERE / "out")
    ap.add_argument("--src", type=Path, help="existing OpenJDK checkout, it gets modified")
    ap.add_argument("--ffi", type=Path, help="existing libffi checkout")
    ap.add_argument("-j", type=int, default=os.cpu_count())
    a = ap.parse_args()

    ver = a.version
    work = a.out / "work"
    work.mkdir(parents=True, exist_ok=True)
    jdk = (a.src or work / f"jdk{ver}").resolve()
    ffi = (a.ffi or work / "libffi").resolve()
    if not a.src:
        fetch(*SOURCES[ver], jdk)
    if not a.ffi:
        fetch(*LIBFFI, ffi)

    build = (work / f"build{ver}").resolve()
    tc = Toolchain()
    patch(jdk, ver)
    gen = build / "gensrc"
    gensrc(jdk, ver, gen)
    ffi_inc, ffi_objs = build_ffi(tc, ffi, build / "ffi", a.j)

    dirs, files = sources(jdk, ver, gen)
    flags = jvm_flags(jdk, ver, dirs, gen, ffi_inc)
    vflags = version_flags(jdk, ver)
    versioned = {"abstract_vm_version.cpp", "vm_version.cpp", "arguments.cpp"}
    loop = loop_flags(tc)
    jobs = [(f, flags + (vflags if f.name in versioned else []) +
             (loop if f.name.startswith("bytecodeInterpreter") else [])) for f in files]
    print(f"Compiling {len(jobs)} files for Java {ver}", flush=True)
    objs = compile_all(tc, jobs, build / "obj", a.j)

    dest = a.out / str(ver) / "libjvm.dylib"
    dest.parent.mkdir(parents=True, exist_ok=True)
    rpaths = ["@loader_path", "@loader_path/..", "@loader_path/../jli"]
    rsp = build / "objs.txt"
    rsp.write_text("\n".join(str(o) for o in objs + ffi_objs))
    run([*tc.cxx, *tc.flags, *tc.link, "-dynamiclib", "-o", dest, f"-Wl,-filelist,{rsp}",
         "-install_name", "@rpath/libjvm.dylib", "-Wl,-dead_strip", "-Wl,-S",
         *[f"-Wl,-rpath,{r}" for r in rpaths],
         "-framework", "CoreFoundation"])
    print(f"Built {dest} ({dest.stat().st_size >> 20} MB)")


if __name__ == "__main__":
    main()
