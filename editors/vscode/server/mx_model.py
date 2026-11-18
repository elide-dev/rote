"""Read literal mx suite metadata for the Java workspace server. Invoked with python3 -I."""
import ast
import json
import sys
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree


def read_suite(path):
    # Suite extensions are executable Python. Only read the declarative 'suite' assignment.
    tree = ast.parse(path.read_bytes(), filename=str(path))
    statements = tree.body[1:] if ast.get_docstring(tree) is not None else tree.body
    if len(statements) != 1 or not isinstance(statements[0], ast.Assign):
        raise ValueError(f"{path}: expected one literal assignment to suite")
    assignment = statements[0]
    if len(assignment.targets) != 1 or not isinstance(assignment.targets[0], ast.Name) or assignment.targets[0].id != "suite":
        raise ValueError(f"{path}: expected a suite assignment")
    try:
        data = ast.literal_eval(assignment.value)
    except (ValueError, SyntaxError) as error:
        raise ValueError(f"{path}: expected a literal suite dictionary") from error
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        raise ValueError(f"{path}: expected a dictionary with a suite name")
    for section in ("projects", "distributions"):
        entries = data.get(section, {})
        if not isinstance(entries, dict):
            raise ValueError(f"{path}: {section} must be a dictionary")
        for key, attrs in entries.items():
            if not isinstance(key, str) or not isinstance(attrs, dict):
                raise ValueError(f"{path}: invalid {section} entry {key!r}")
            for field in ("sourceDirs", "dependencies", "distDependencies", "generatedDependencies", "requires"):
                values = attrs.get(field, [])
                if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                    raise ValueError(f"{path}: {key}.{field} must be a list of strings")
            concealed = attrs.get("requiresConcealed", {})
            if (not isinstance(concealed, dict) or any(not isinstance(module, str) or
                    not isinstance(packages, list) or not all(isinstance(pkg, str) for pkg in packages)
                    for module, packages in concealed.items())):
                raise ValueError(f"{path}: {key}.requiresConcealed must map modules to lists of packages")
    return data


def qualified(suite, name):
    return name if ":" in name else f"{suite}:{name}"


def project_inputs(suite_dir, name, attrs):
    directory = suite_dir / attrs.get("dir", str(Path(attrs.get("subDir", "")) / name))
    roots = [directory / path for path in attrs.get("sourceDirs", [])]
    roots = [p for p in roots if p.is_dir()]
    output = suite_dir / "mxbuild" / name
    generated = output / "src_gen"
    if generated.is_dir():
        roots.append(generated.resolve())
    binaries = []
    if (output / "bin").is_dir():
        binaries.append((output / "bin").resolve())
    # mx writes absolute dependency JARs into Eclipse metadata for this project.
    # On a fresh checkout the source closure below is sufficient for in-repo dependencies.
    classpath = directory / ".classpath"
    if classpath.is_file():
        for entry in ElementTree.parse(classpath).getroot().findall("classpathentry"):
            if entry.get("kind") == "lib":
                jar = directory / entry.get("path", "")
                if jar.is_file() and jar.suffix == ".jar":
                    binaries.append(jar.absolute())
    return roots, binaries


def visualizer_projects(base):
    # Graal's mx NetBeansProject delegates to a Maven reactor. Only model its
    # declared same-reactor dependencies, without running Maven or resolving plugins.
    pom = base / "pom.xml"
    if not pom.is_file():
        return {}
    parent = ElementTree.parse(pom).getroot()
    group = parent.findtext("{*}groupId")
    version = parent.findtext("{*}version")
    artifact = parent.findtext("{*}artifactId")
    if not (group and version and artifact):
        return {}
    modules = {}
    for item in parent.findall("{*}modules/{*}module"):
        folder = (base / item.text).resolve()
        if folder.parent != base.resolve() or not (folder / "pom.xml").is_file():
            continue
        child = ElementTree.parse(folder / "pom.xml").getroot()
        if (child.findtext("{*}parent/{*}groupId") != group or child.findtext("{*}parent/{*}version") != version
                or child.findtext("{*}parent/{*}artifactId") != artifact or child.findtext("{*}groupId", group) != group
                or child.findtext("{*}version", version) != version or not child.findtext("{*}artifactId")):
            continue
        modules[child.findtext("{*}artifactId")] = (base / item.text, child)
    result = {}
    for name, (folder, child) in modules.items():
        main, test = [], [name]
        for dep in child.findall("{*}dependencies/{*}dependency"):
            artifact = dep.findtext("{*}artifactId")
            if (artifact not in modules or dep.findtext("{*}groupId") not in (group, "${project.groupId}")
                    or dep.findtext("{*}version") not in (version, "${project.version}")):
                continue
            scope = dep.findtext("{*}scope", "compile")
            if scope in ("compile", "provided"):
                main.append(artifact)
            elif scope == "test":
                test.append(artifact + (".tests" if dep.findtext("{*}type") == "test-jar" else ""))
        for source, key, deps in (("main", name, main), ("test", name + ".tests", test)):
            root = folder / "src" / source / "java"
            output = folder / "target" / ("classes" if source == "main" else "test-classes")
            result[qualified(group, key)] = (
                {"dependencies": deps}, [root] if root.is_dir() else [], [output] if output.is_dir() else [])
    return result


def build(workspace, jdk):
    projects, distributions = {}, {}
    for reactor in ("IdealGraphVisualizer", "C1Visualizer"):
        projects.update(visualizer_projects(workspace / "visualizer" / reactor))
    overlays = defaultdict(list)
    for path in sorted(workspace.glob("*/mx.*/suite.py")):
        suite = read_suite(path)
        name = suite["name"]
        for item, attrs in suite.get("projects", {}).items():
            key = qualified(name, item)
            roots, binaries = project_inputs(path.parents[1], item, attrs)
            projects[key] = attrs, roots, binaries
            if "overlayTarget" in attrs and roots:
                release = int(attrs.get("multiReleaseJarVersion", "8"))
                if release <= jdk:
                    overlays[qualified(name, attrs["overlayTarget"])].append((release, key))
        for item, attrs in suite.get("distributions", {}).items():
            distributions[qualified(name, item)] = attrs

    result = []
    for owner, (_, own_roots, _) in projects.items():
        if not own_roots:
            continue
        # Iterate only declared dependency edges. When reading a distribution, apply its
        # multi-release overlays in JDK selection order. A base project's own task still
        # sees its own source first, and editing an overlay keeps that overlay first.
        seen, sources, binaries, modules, exports = set(), {}, {}, {}, {}
        def visit(key, in_distribution=False):
            identity = (key, in_distribution)
            if identity in seen:
                return
            seen.add(identity)
            suite, _ = key.split(":", 1)
            if key in distributions:
                attrs = distributions[key]
                for edge in attrs.get("dependencies", []) + attrs.get("distDependencies", []):
                    visit(qualified(suite, edge), True)
                return
            if key not in projects:
                return  # An unavailable external library is left unresolved.
            attrs, source_roots, classpath = projects[key]
            if in_distribution and key != owner:
                variants = sorted(overlays[key], reverse=True)
                for _, overlay in variants:
                    sources.update(dict.fromkeys(projects[overlay][1]))
                    binaries.update(dict.fromkeys(projects[overlay][2]))
                for _, overlay in variants:
                    visit(overlay)
            sources.update(dict.fromkeys(source_roots))
            binaries.update(dict.fromkeys(classpath))
            modules.update(dict.fromkeys(attrs.get("requires", [])))
            for module, packages in attrs.get("requiresConcealed", {}).items():
                modules[module] = None
                exports.update(dict.fromkeys(f"{module}/{pkg}=ALL-UNNAMED" for pkg in packages))
            edges = attrs.get("dependencies", []) + attrs.get("generatedDependencies", [])
            if "overlayTarget" in attrs:
                edges = [attrs["overlayTarget"], *edges]
            for edge in edges:
                visit(qualified(suite, edge))

        visit(owner)
        # A GraalVM-hosted javac otherwise resolves org.graalvm.word and friends from its
        # own runtime image ahead of the checkout. Use Java SE and the project's declared
        # JDK extensions, including JVMCI, within the compiler task only.
        system_modules = {"java.se", "jdk.unsupported", "jdk.compiler", *modules}
        options = ["--limit-modules=" + ",".join(sorted(system_modules))]
        if modules:
            options.append("--add-modules=" + ",".join(sorted(modules)))
        options.extend("--add-exports=" + value for value in sorted(exports))
        result.append(dict(roots=list(map(str, own_roots)), sources=list(map(str, sources)),
                           binaries=list(map(str, binaries)), options=options))
    return result


if __name__ == "__main__":
    try:
        json.dump(build(Path(sys.argv[1]), int(sys.argv[2])), sys.stdout, separators=(",", ":"))
    except (OSError, SyntaxError, ValueError, TypeError, ElementTree.ParseError) as error:
        sys.exit(str(error))
