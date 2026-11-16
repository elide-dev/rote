"""Load the versioned evaluation contract and corpus manifest."""

from dataclasses import dataclass
import json
import tomllib

from . import paths

EVALUATION = paths.CONFIG / "evaluation-v1.toml"
EVALUATION_V2 = paths.CONFIG / "evaluation-v2.toml"
CORPUS = paths.CORPUS / "projects-v1.toml"
INPUT_FILES = (("package.json", "package_json"), ("package-lock.json", "package_lock"),
               ("tsconfig.json", "tsconfig"))


@dataclass(frozen=True)
class Config:
    id: str
    typescript: str
    options: str          # canonical JSON of compilerOptions as written

    @property
    def options_dict(self):
        return json.loads(self.options)


@dataclass(frozen=True)
class Project:
    id: str
    repo: str
    commit: str
    digests: tuple        # ((file name, sha256), ...) for files the project has
    locked_typescript: str
    configs: tuple


@dataclass(frozen=True)
class Corpus:
    revision: str
    roots: tuple
    projects: tuple

    def runs(self):
        return [(p, c) for p in self.projects for c in p.configs]


def load_evaluation(path=EVALUATION):
    with path.open("rb") as handle:
        return tomllib.load(handle)


def load_evaluation_v2(path=EVALUATION_V2):
    return load_evaluation(path)


def load_corpus(path=CORPUS):
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    projects, seen = [], set()
    for raw in data["project"]:
        configs = tuple(Config(c["id"], c["typescript"],
                               json.dumps(c.get("options", {}), sort_keys=True))
                        for c in raw["config"])
        ids = [c.id for c in configs]
        if len(set(ids)) != len(ids):
            raise SystemExit(f"{raw['id']}: duplicate configuration id")
        if raw["id"] in seen:
            raise SystemExit(f"duplicate project {raw['id']}")
        seen.add(raw["id"])
        digests = tuple((name, raw[field]) for name, field in INPUT_FILES if field in raw)
        projects.append(Project(raw["id"], raw["repo"], raw["commit"], digests,
                                raw.get("locked_typescript", ""), configs))
    return Corpus(data["revision"], tuple(data["roots"]), tuple(projects))
