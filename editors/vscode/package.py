"""Build a deterministic, installable VSIX with the Java server as a local asset."""

import json
import sys
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def build(output, inputs):
    assets = {("server.jar" if p.suffix == ".jar" else p.name): p for p in inputs}
    package = json.loads(assets["package.json"].read_text())
    manifest = ET.Element("PackageManifest", Version="2.0.0",
                          xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011")
    meta = ET.SubElement(manifest, "Metadata")
    ET.SubElement(meta, "Identity", Id=package["name"], Version=package["version"],
                  Publisher=package["publisher"], Language="en-US")
    ET.SubElement(meta, "DisplayName").text = package["displayName"]
    ET.SubElement(meta, "Description").text = package["description"]
    props = ET.SubElement(meta, "Properties")
    ET.SubElement(props, "Property", Id="Microsoft.VisualStudio.Code.Engine", Value=package["engines"]["vscode"])
    installation = ET.SubElement(manifest, "Installation")
    ET.SubElement(installation, "InstallationTarget", Id="Microsoft.VisualStudio.Code")
    ET.SubElement(manifest, "Dependencies")
    files = ET.SubElement(manifest, "Assets")
    ET.SubElement(files, "Asset", Type="Microsoft.VisualStudio.Code.Manifest", Path="extension/package.json", Addressable="true")
    ET.SubElement(files, "Asset", Type="Microsoft.VisualStudio.Services.Content.Details", Path="extension/README.md", Addressable="true")
    types = ET.Element("Types", xmlns="http://schemas.openxmlformats.org/package/2006/content-types")
    for ext, mime in {"json": "application/json", "js": "application/javascript", "jar": "application/java-archive",
                      "md": "text/markdown", "vsixmanifest": "text/xml"}.items():
        ET.SubElement(types, "Default", Extension=ext, ContentType=mime)
    with ZipFile(output, "w") as archive:
        def write(name, data):
            entry = ZipInfo(name)
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)

        write("extension.vsixmanifest", ET.tostring(manifest, encoding="utf-8", xml_declaration=True))
        write("[Content_Types].xml", ET.tostring(types, encoding="utf-8", xml_declaration=True))
        for name, path in sorted(assets.items()):
            write("extension/" + name, path.read_bytes())


if __name__ == "__main__":
    build(sys.argv[1], map(Path, sys.argv[2:]))
