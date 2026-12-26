def apply(jdk, ver, edit):
    hs = jdk / ("hotspot/src" if ver == 8 else "src/hotspot")
    sub = "vm/" if ver == 8 else ""
    os_bsd = hs / f"os/bsd/{sub}os_bsd.cpp"
    os_zero = hs / f"os_cpu/bsd_zero/{sub}os_bsd_zero.cpp"

    # Zero runs no code
    edit(os_bsd, (r"\bPROT_EXEC\b", "PROT_NONE"), (r"\bMAP_JIT\b", "0"))
    if ver == 25:
        edit(hs / "os/posix/os_posix.cpp", (r"\bPROT_EXEC\b", "PROT_NONE"))

    edit(os_zero,
         (r"(::ucontext_get_pc\([^)]*\) \{\n)  ShouldNotCallThis\(\);\n  return \w+;",
          r"\1  return uc == NULL ? (address) NULL : (address) uc->uc_mcontext->__ss.__pc;"),
         (r"(::(?:fetch_frame_from_context|print_context|print_register_info|print_tos_pc)\([^)]*\) \{\n)"
          r"  ShouldNotCallThis\(\);\n", r"\1"))
    if ver != 8:
        edit(os_zero, (r"^  pthread_jit_write_protect_np\(.*\);", ""))
    if ver == 25:
        edit(hs / "os/bsd/memMapPrinter_macosx.cpp", (r"^#include <mach/mach_vm.h>$", ""))
    if ver == 8:
        share = hs / "share/vm"
        edit(share / "oops/cpCache.hpp", (r"\(\(-1\) << tos_state_shift\)", "(-(1 << tos_state_shift))"))
        edit(share / "code/dependencies.hpp", (r"\(\(-1\) << FIRST_TYPE\)", "(-(1 << FIRST_TYPE))"))
        edit(share / "code/compiledIC.cpp", (r"entry == false", "entry == NULL"))

    order = "orderAccess_bsd_zero" + (".inline.hpp" if ver == 8 else ".hpp")
    acquire = "__atomic_thread_fence(__ATOMIC_ACQUIRE)"
    release = "__atomic_thread_fence(__ATOMIC_RELEASE)"
    path = hs / f"os_cpu/bsd_zero/{sub}{order}"
    if ver == 8:
        edit(path, (r"(define READ_MEM_BARRIER +)__sync_synchronize\(\)", r"\1" + acquire),
             (r"(define WRITE_MEM_BARRIER +)__sync_synchronize\(\)", r"\1" + release))
    else:
        edit(path, (r"(OrderAccess::(?:loadload|loadstore|acquire)\(\) +\{) LIGHT_MEM_BARRIER", r"\1 " + acquire),
             (r"(OrderAccess::(?:storestore|release)\(\) +\{) LIGHT_MEM_BARRIER", r"\1 " + release))
