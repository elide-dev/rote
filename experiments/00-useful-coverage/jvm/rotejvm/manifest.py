"""Load the versioned JVM evaluation contract and corpus manifest."""

from dataclasses import dataclass
import tomllib

from . import paths

EVALUATION = paths.CONFIG / "evaluation-v1.toml"
EVALUATION_V2 = paths.CONFIG / "evaluation-v2.toml"   # producer-backfill store (draft)
CORPUS = None   # corpus/projects-<revision>.toml; see paths.corpus_revision()
RESOLVERS = ("maven", "elide")   # Gradle was removed by decision (2026-11-16)
USAGES = ("java-runtime", "java-api")
ENVIRONMENTS = ("standard-jvm",)   # android needs Gradle variant selection: dropped


@dataclass(frozen=True)
class Config:
    id: str
    resolver: str
    jvm: int
    usage: str = "java-runtime"
    environment: str = "standard-jvm"


@dataclass(frozen=True)
class Project:
    name: str
    language: str
    root: str            # group:module:version of the consumer artifact
    private: tuple       # group:module of components that are the consumer's own code
    configs: tuple

    @property
    def id(self):
        return f"{self.name}-{self.root.rsplit(':', 1)[1]}"

    def is_private(self, group_module):
        return group_module in self.private


@dataclass(frozen=True)
class Corpus:
    revision: str
    projects: tuple

    def runs(self):
        return [(p, c) for p in self.projects for c in p.configs]


def load_evaluation(path=EVALUATION):
    with path.open("rb") as handle:
        return tomllib.load(handle)


def corpus_path(rev=None):
    return paths.CORPUS / f"projects-{rev or paths.corpus_revision()}.toml"


def load_corpus(path=None):
    path = path or corpus_path()
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    projects, seen = [], set()
    for raw in data["project"]:
        configs = []
        for cfg in raw["config"]:
            c = Config(cfg["id"], cfg["resolver"], int(cfg["jvm"]), cfg.get("usage", "java-runtime"),
                       cfg.get("environment", "standard-jvm"))
            if c.resolver not in RESOLVERS or c.usage not in USAGES or c.environment not in ENVIRONMENTS:
                raise SystemExit(f"{raw['name']}/{c.id}: unsupported configuration {c}")
            if c.resolver == "maven" and c.usage != "java-runtime":
                raise SystemExit(f"{raw['name']}/{c.id}: Maven resolves the runtime closure only")
            configs.append(c)
        if len({c.id for c in configs}) != len(configs):
            raise SystemExit(f"{raw['name']}: duplicate configuration id")
        if raw["language"] not in ("java", "kotlin"):
            raise SystemExit(f"{raw['name']}: language must be java or kotlin")
        project = Project(raw["name"], raw["language"], raw["root"], tuple(raw["private"]),
                          tuple(configs))
        if project.id in seen:
            raise SystemExit(f"duplicate project {project.id}")
        seen.add(project.id)
        projects.append(project)
    return Corpus(data["revision"], tuple(projects))
