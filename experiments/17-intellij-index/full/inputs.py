"""Record ordered mx/JDK inputs without publishing host-local paths."""
import hashlib
import os
from pathlib import Path


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inputs(args, checkout, jdk):
    def portable(value):
        return value.replace(str(checkout) + "/", "$CHECKOUT/").replace(str(jdk) + "/", "$JDK/")
    def artifact(name):
        path = Path(name)
        if path.is_file():
            return {"name": path.name, "sha256": file_digest(path)}
        if path.is_dir():
            members = {p.relative_to(path).as_posix(): file_digest(p) for p in sorted(path.rglob("*.class"))}
            return {"classes": members}
        return {"missing": portable(str(path))}
    result = {}
    options = []
    i = 0
    while i < len(args):
        key = args[i]
        if key in ("-cp", "-classpath", "--class-path", "-processorpath", "--processor-path", "--module-path", "-p"):
            paths = args[i + 1].split(os.pathsep)
            result[key] = [artifact(p) for p in paths if p]
            options += [key, key + "-inputs"]
            i += 2
        elif key.startswith("@") and Path(key[1:]).is_file():
            entries = Path(key[1:]).read_text().splitlines()
            options.extend(portable(entry) for entry in entries)
            i += 1
        else:
            options.append(portable(key))
            i += 1
    result["options"] = options
    return result


def portable_context(context):
    # Output directories are local destinations, independent of input identity.
    options = list(context["options"])
    for index, option in enumerate(options[:-1]):
        if option in ("-d", "-s", "-h"):
            options[index + 1] = {"-d": "$CLASS_OUTPUT", "-s": "$SOURCE_OUTPUT", "-h": "$HEADER_OUTPUT"}[option]
    return dict(context, options=options)


def preserve_archives(args, context, directory):
    import shutil
    import tempfile
    directory.mkdir(parents=True, exist_ok=True)
    for option, rows in context.items():
        if option == "options":
            continue
        paths = [Path(p) for p in args[args.index(option) + 1].split(os.pathsep) if p]
        for path, row in zip(paths, rows, strict=True):
            if "sha256" not in row:
                continue
            destination = directory / row["sha256"] / path.name
            if destination.exists():
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temp, path.open("rb") as stream:
                shutil.copyfileobj(stream, temp)
            copy = Path(temp.name)
            if file_digest(copy) != row["sha256"]:
                copy.unlink()
                raise ValueError(f"Compiler input changed during capture: {path}")
            copy.replace(destination)
