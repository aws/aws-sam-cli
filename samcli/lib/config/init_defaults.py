"""
Values that sam init writes into the samconfig file of every new project
"""

from dataclasses import dataclass
from enum import Enum
from typing import Any, List

from samcli.lib.utils.packagetype import IMAGE, ZIP


class WritingType(Enum):
    ZIP = ZIP
    Image = IMAGE
    Both = "BOTH"


@dataclass
class Default:
    writing_type: WritingType
    key: str
    value: Any
    command: List[str]


# sam init also writes stack_name, set to the project name, so it isn't listed here.
# Kept outside samcli.lib.init so the config file warning can import it without loading cookiecutter.
INIT_DEFAULTS: List[Default] = [
    Default(writing_type=WritingType.ZIP, key="cached", value=True, command=["build"]),
    Default(writing_type=WritingType.Both, key="parallel", value=True, command=["build"]),
    Default(writing_type=WritingType.Both, key="lint", value=True, command=["validate"]),
    Default(writing_type=WritingType.Both, key="capabilities", value="CAPABILITY_IAM", command=["deploy"]),
    Default(writing_type=WritingType.Both, key="confirm_changeset", value=True, command=["deploy"]),
    # NOTE(sriram-mv): Template is still uploaded to s3 regardless of Package Type.
    Default(writing_type=WritingType.Both, key="resolve_s3", value=True, command=["package"]),
    Default(writing_type=WritingType.Both, key="resolve_s3", value=True, command=["deploy"]),
    Default(writing_type=WritingType.Image, key="resolve_image_repos", value=True, command=["deploy"]),
    Default(writing_type=WritingType.Both, key="watch", value=True, command=["sync"]),
    Default(writing_type=WritingType.Both, key="warm_containers", value="EAGER", command=["local", "start-api"]),
    Default(writing_type=WritingType.Both, key="warm_containers", value="EAGER", command=["local", "start-lambda"]),
]
