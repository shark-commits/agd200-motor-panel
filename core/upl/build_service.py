"""Isolated offline compiler adapter for the existing PCSuite 14 toolchain."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


@dataclass(frozen=True)
class CompileResult:
    success: bool
    log: str
    source_sha256: str
    artifacts: dict


class UPLBuildService:
    def __init__(self, tool_path):
        self.tool_path = Path(tool_path).resolve(strict=True)
        self._result = None

    def compile(self, source_path, output_dir):
        source = Path(source_path).resolve(strict=True)
        if source.suffix.lower() != '.pup2':
            raise ValueError('Expected a .pup2 source file')
        output = Path(output_dir).resolve()
        output.mkdir(parents=True, exist_ok=True)
        digest = sha256(source.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory(prefix='agd200_compile_') as temp:
            staged = Path(temp) / source.name
            shutil.copy2(source, staged)
            constants = source.parent / 'uphGeneralConstants.puh2'
            if constants.is_file():
                shutil.copy2(constants, Path(temp) / constants.name)
            proc = subprocess.run(
                [sys.executable, str(self.tool_path), '--offline', '--src', str(staged)],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                env={**__import__('os').environ, 'PYTHONIOENCODING': 'utf-8'},
                timeout=120)
            artifacts = {}
            if proc.returncode == 0:
                for ext in ('.cup', '.cupb'):
                    artifact = staged.with_suffix(ext)
                    if not artifact.is_file():
                        raise RuntimeError('Compiler did not produce ' + ext)
                    destination = output / (digest[:16] + ext)
                    shutil.copy2(artifact, destination)
                    artifacts[ext] = {'path': str(destination),
                                      'sha256': sha256(destination.read_bytes()).hexdigest()}
            self._result = CompileResult(proc.returncode == 0, proc.stdout + proc.stderr,
                                         digest, artifacts)
        return self._result

    def get_compile_result(self):
        return self._result
