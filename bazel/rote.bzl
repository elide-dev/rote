"""Produce the JVM pilot attachment for an exact Maven release."""

def _rote_jvm_index_impl(ctx):
    index = ctx.actions.declare_file(ctx.label.name + "-rote-index.jar")
    args = ctx.actions.args()
    args.add("produce")
    args.add(ctx.file.artifact)
    args.add(ctx.file.sources if ctx.file.sources else "-")
    args.add(index)
    args.add_all(ctx.files.classpath)
    ctx.actions.run(
        executable = ctx.executable._producer,
        arguments = [args],
        inputs = [ctx.file.artifact] + ctx.files.sources + ctx.files.classpath,
        outputs = [index],
        mnemonic = "RoteJvmIndex",
        progress_message = "Indexing %{label}",
    )
    return [DefaultInfo(files = depset([index]))]

rote_jvm_index = rule(
    implementation = _rote_jvm_index_impl,
    doc = "Indexes a release JAR against its optional sources and ordered producer classpath.",
    attrs = {
        "artifact": attr.label(allow_single_file = [".jar"], mandatory = True),
        "sources": attr.label(allow_single_file = [".jar", ".srcjar"]),
        "classpath": attr.label_list(allow_files = [".jar"]),
        "_producer": attr.label(default = "//jvm:rote", executable = True, cfg = "exec"),
    },
)
