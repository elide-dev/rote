"""Load the versioned evaluation contract and corpus manifest."""

from dataclasses import dataclass
import tomllib

from . import paths

EVALUATION = paths.CONFIG / "evaluation-v1.toml"
EVALUATION_V2 = paths.CONFIG / "evaluation-v2.toml"
CORPUS = paths.CORPUS / "projects-v1.toml"


@dataclass(frozen=True)
class Config:
    id: str
    target: str
    features: tuple
    no_default_features: bool

    def cargo_args(self):
        args = ["--target", self.target]
        if self.no_default_features:
            args.append("--no-default-features")
        if self.features:
            args += ["--features", ",".join(self.features)]
        return args


@dataclass(frozen=True)
class Project:
    name: str
    version: str
    checksum: str
    configs: tuple

    @property
    def id(self):
        return f"{self.name}-{self.version}"


@dataclass(frozen=True)
class Corpus:
    revision: str
    projects: tuple

    def runs(self):
        return [(p, c) for p in self.projects for c in p.configs]


def load_evaluation(path=EVALUATION):
    with path.open("rb") as handle:
        return tomllib.load(handle)


def load_corpus(path=CORPUS):
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    projects = []
    seen = set()
    for raw in data["project"]:
        configs = []
        for cfg in raw["config"]:
            configs.append(Config(cfg["id"], cfg["target"], tuple(cfg.get("features", ())),
                                  bool(cfg.get("no_default_features", False))))
        ids = [c.id for c in configs]
        if len(set(ids)) != len(ids):
            raise SystemExit(f"{raw['name']}: duplicate configuration id")
        project = Project(raw["name"], raw["version"], raw["checksum"], tuple(configs))
        if project.id in seen:
            raise SystemExit(f"duplicate project {project.id}")
        seen.add(project.id)
        projects.append(project)
    return Corpus(data["revision"], tuple(projects))
