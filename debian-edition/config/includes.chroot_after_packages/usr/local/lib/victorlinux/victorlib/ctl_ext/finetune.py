"""victor-ctl finetune ...: owner-local dataset prep, ROCm presets, training receipts, GGUF export.

No HTTP listener, no downloads, no automatic model promotion.
"""
import finetune_cli
import finetune_dataset
import finetune_export
import finetune_job
import finetune_presets
from ..common import VictorError

NAME = "finetune"


def register(sp):
    p = sp.add_parser(NAME, help="owner-local small-LLM LoRA/QLoRA training and GGUF export")
    s = p.add_subparsers(dest="cmd", required=True)
    finetune_cli.add_commands(s)


def handle(a):
    try:
        return finetune_cli.handle(a)
    except (
        finetune_cli.CliError,
        finetune_dataset.DatasetError,
        finetune_presets.PreflightError,
        finetune_job.JobError,
        finetune_export.ExportError,
        ValueError,
    ) as e:
        raise VictorError(str(e))
