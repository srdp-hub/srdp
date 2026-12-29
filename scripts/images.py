"""Print the images of `deploy/images.toml` for a workflow matrix or a `just` recipe.

Usage:
    python scripts/images.py check    JSON matrix of every image
    python scripts/images.py publish  JSON matrix of the images a release publishes
    python scripts/images.py local    One tab-separated line per published image

Runs on the standard library only, so a workflow needs no dependencies.
"""

import json
import sys
import tomllib
from pathlib import Path
from typing import Literal, TypedDict

REPO_ROOT = Path(__file__).resolve().parents[1]
IMAGES_FILE = REPO_ROOT / "deploy" / "images.toml"
REGISTRIES = {"platform", "project"}
STRING_FIELDS = ("name", "context", "dockerfile", "registry")


class Image(TypedDict):
    """One image of `deploy/images.toml`."""

    name: str
    context: str
    dockerfile: str
    registry: Literal["platform", "project"]
    publish: bool
    build_args: list[str]


def parse_image(entry: dict[str, object]) -> Image:
    """Validate one ``[[image]]`` table.

    Args:
        entry: The table as ``tomllib`` returns it.

    Returns:
        The validated image.

    Raises:
        ValueError: If a field is missing, unknown or has a wrong value.
        TypeError: If ``publish`` is not a boolean.
    """
    unknown = set(entry) - {*STRING_FIELDS, "publish", "build_args"}
    if unknown:
        msg = f"Unknown image fields {sorted(unknown)} in {entry}"
        raise ValueError(msg)
    for field in STRING_FIELDS:
        if not isinstance(entry.get(field), str) or not entry[field]:
            msg = f"Image field {field!r} must be a non-empty string in {entry}"
            raise ValueError(msg)
    if entry["registry"] not in REGISTRIES:
        msg = f"Image registry must be one of {sorted(REGISTRIES)} in {entry}"
        raise ValueError(msg)
    publish = entry.get("publish")
    if not isinstance(publish, bool):
        msg = f"Image field 'publish' must be true or false in {entry}"
        raise TypeError(msg)
    build_args = entry.get("build_args", [])
    if not isinstance(build_args, list) or not all(isinstance(arg, str) and arg for arg in build_args):
        msg = f"Image field 'build_args' must be a list of names in {entry}"
        raise ValueError(msg)
    return Image(
        name=str(entry["name"]),
        context=str(entry["context"]),
        dockerfile=str(entry["dockerfile"]),
        registry="platform" if entry["registry"] == "platform" else "project",
        publish=publish,
        build_args=[str(arg) for arg in build_args],
    )


def load_images(path: Path = IMAGES_FILE) -> list[Image]:
    """Read and validate every image of the list.

    Args:
        path: The images file.

    Returns:
        The images in file order.

    Raises:
        ValueError: If the list is empty, an image is invalid or a name repeats.
        TypeError: If an image has a non-boolean ``publish``.
    """
    entries = tomllib.loads(path.read_text()).get("image", [])
    if not isinstance(entries, list) or not entries:
        msg = f"{path} has no [[image]] tables"
        raise ValueError(msg)
    images = [parse_image(entry) for entry in entries]
    names = [image["name"] for image in images]
    if len(names) != len(set(names)):
        msg = f"{path} repeats an image name: {names}"
        raise ValueError(msg)
    return images


def matrix(images: list[Image]) -> str:
    """Return the images as a compact JSON matrix for ``fromJSON``.

    Args:
        images: The images to include.

    Returns:
        A JSON list of objects with name, context and dockerfile.
    """
    return json.dumps(
        [{"name": i["name"], "context": i["context"], "dockerfile": i["dockerfile"]} for i in images],
        separators=(",", ":"),
    )


def local_lines(images: list[Image]) -> str:
    """Return one tab-separated line per image for a shell loop.

    Args:
        images: The images to include.

    Returns:
        Lines of name, context, dockerfile, registry and comma-separated build args.
    """
    return "\n".join(
        "\t".join((i["name"], i["context"], i["dockerfile"], i["registry"], ",".join(i["build_args"]))) for i in images
    )


def main(argv: list[str]) -> int:
    """Print the requested view of the image list.

    Args:
        argv: The command-line arguments without the program name.

    Returns:
        0 on success, 2 for an unknown command.
    """
    images = load_images()
    published = [image for image in images if image["publish"]]
    views = {
        "check": lambda: matrix(images),
        "publish": lambda: matrix(published),
        "local": lambda: local_lines(published),
    }
    if len(argv) != 1 or argv[0] not in views:
        sys.stderr.write(f"usage: images.py {{{'|'.join(views)}}}\n")
        return 2
    sys.stdout.write(views[argv[0]]() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
