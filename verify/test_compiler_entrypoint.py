#!/usr/bin/env python3
"""Offline CLI-contract regressions; the compiler is replaced by an argv recorder."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ENTRYPOINT = Path(__file__).resolve().parents[1] / "docker/compiler/entrypoint.sh"


class CompilerEntrypointTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="iree-entrypoint-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.record = self.directory / "argv.json"
        executable = self.directory / "iree-compile"
        executable.write_text(
            "#!/usr/bin/env python3\n"
            "import json,os,sys\n"
            "from pathlib import Path\n"
            "Path(os.environ['RECORDED_ARGS']).write_text(json.dumps(sys.argv[1:]))\n"
            "status=int(os.environ.get('COMPILER_EXIT','0'))\n"
            "if status: sys.exit(status)\n"
            "args=sys.argv[1:]\n"
            "Path(args[args.index('-o')+1]).write_bytes(b'test-vmfb')\n"
        )
        executable.chmod(0o755)
        self.environment = dict(os.environ, PATH=str(self.directory) + os.pathsep + os.environ["PATH"],
                                RECORDED_ARGS=str(self.record), TMPDIR=str(self.directory))
        self.environment.pop("VULKAN_TARGET", None)

    def invoke(self, *arguments, **environment):
        return subprocess.run(["bash", str(ENTRYPOINT), *arguments], cwd=self.directory,
                              env=dict(self.environment, **environment), capture_output=True, text=True, timeout=10)

    def arguments(self):
        return json.loads(self.record.read_text())

    def test_generic_vulkan_preserves_stablehlo_and_precision_options(self):
        result = self.invoke("compile-vulkan", "model with spaces.mlir", "--target", "generic",
                             "--out", "output with spaces.vmfb", "--iree-input-type=stablehlo",
                             "--iree-input-demote-f32-to-f16=false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.arguments(), ["model with spaces.mlir", "--iree-hal-target-backends=vulkan-spirv",
                         "--iree-input-type=stablehlo", "--iree-input-demote-f32-to-f16=false", "-o", "output with spaces.vmfb"])

    def test_existing_mali_default_is_preserved(self):
        result = self.invoke("compile-vulkan", "model.mlir")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--iree-vulkan-target=valhall4", self.arguments())

    def test_generic_environment_and_explicit_target_override(self):
        self.assertEqual(self.invoke("compile-vulkan", "model.mlir", VULKAN_TARGET="generic").returncode, 0)
        self.assertFalse(any(a.startswith("--iree-vulkan-target=") for a in self.arguments()))
        self.assertEqual(self.invoke("compile-vulkan", "model.mlir", "--target", "valhall4", VULKAN_TARGET="generic").returncode, 0)
        self.assertIn("--iree-vulkan-target=valhall4", self.arguments())

    def test_linux_arm64_has_generic_gnu_target_without_android_linker(self):
        result = self.invoke("compile-cpu", "model.mlir", "--target", "linux-arm64", "--iree-input-type=stablehlo")
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.arguments()
        self.assertIn("--iree-llvmcpu-target-triple=aarch64-unknown-linux-gnu", args)
        self.assertIn("--iree-llvmcpu-target-cpu=generic", args)
        self.assertIn("--iree-input-type=stablehlo", args)
        self.assertFalse(any("android" in a or "system-linker" in a or "link-embedded=false" in a for a in args))

    def test_existing_arm64_still_targets_android(self):
        result = self.invoke("compile-cpu", "model.mlir", "--target", "arm64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--iree-llvmcpu-target-triple=aarch64-linux-android29", self.arguments())
        self.assertIn("--iree-llvmcpu-link-embedded=false", self.arguments())

    def test_host_cpu_override_and_f16_are_forwarded(self):
        result = self.invoke("compile-cpu", "model.mlir", "--cpu", "generic", "--f16")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--iree-llvmcpu-target-cpu=generic", self.arguments())
        self.assertIn("--iree-input-demote-f32-to-f16", self.arguments())

    def test_host_without_extra_flags_works_with_empty_arrays(self):
        result = self.invoke("compile-cpu", "model.mlir")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.arguments(), ["model.mlir", "--iree-hal-target-backends=llvm-cpu", "-o", "model_cpu_host.vmfb"])

    def test_separator_preserves_raw_arguments_without_reparsing(self):
        result = self.invoke("compile-vulkan", "model.mlir", "--target", "generic", "--",
                             "--some-compiler-option", "a value with spaces", "literal$(not-a-command)")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.arguments()[2:-2], ["--some-compiler-option", "a value with spaces", "literal$(not-a-command)"])

    def test_missing_wrapper_values_never_invoke_compiler(self):
        for command, option in (("compile-vulkan", "--out"), ("compile-vulkan", "--target"),
                                ("compile-cpu", "--out"), ("compile-cpu", "--target"), ("compile-cpu", "--cpu")):
            for tail in ([], ["--f16"], [""]):
                with self.subTest(command=command, option=option, tail=tail):
                    result = self.invoke(command, "model.mlir", option, *tail)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("missing value", result.stderr)
                    self.assertFalse(self.record.exists())

    def test_unknown_cpu_target_never_invokes_compiler(self):
        self.assertEqual(self.invoke("compile-cpu", "model.mlir", "--target", "unknown").returncode, 2)
        self.assertFalse(self.record.exists())

    def test_compiler_errors_propagate_and_unknown_flags_are_not_discarded(self):
        result = self.invoke("compile-vulkan", "model.mlir", "--unknown-option", COMPILER_EXIT="37")
        self.assertEqual(result.returncode, 37)
        self.assertIn("--unknown-option", self.arguments())
        self.assertNotIn("Done:", result.stdout)


if __name__ == "__main__":
    unittest.main()
