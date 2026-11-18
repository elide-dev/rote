package rote.jvm;

import com.google.gson.JsonArray;
import java.io.IOException;
import java.io.PrintStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** Campaign producer and whole-release reader for the JVM transport prototype. */
public final class Rote {
  private static final String USAGE = """
      produce BINARY SOURCES_OR_DASH INDEX [DEPENDENCY_JAR ...]
      query BINARY INDEX declaration|prefix|references TERM
      workspace CHECKOUT REPOSITORY_URL MANIFEST CACHE FILE LINE COLUMN definition|usages|index|docs
      navigate FILE LINE COLUMN BINARY INDEX [BINARY INDEX ...]
      closure-references SYMBOL BINARY INDEX [BINARY INDEX ...]
      stub BINARY INDEX OUTPUT_JAR
      own JAVA_SOURCE_DIR BINARY INDEX [BINARY INDEX ...]""";

  public static void main(String[] args) {
    try {
      run(args, System.out);
    } catch (Exception e) {
      System.err.println("rote: " + e.getMessage());
      System.exit(1);
    }
  }

  private static Path path(String arg) {
    Path wd = Path.of(System.getenv().getOrDefault("BUILD_WORKING_DIRECTORY", ""));
    return wd.resolve(arg).toAbsolutePath().normalize();
  }

  static void run(String[] args, PrintStream out) throws Exception {
    if (args.length == 0) throw new IllegalArgumentException(USAGE);
    switch (args[0]) {
      case "produce" -> {
        if (args.length < 4) throw new IllegalArgumentException(USAGE);
        Path sources = args[2].equals("-") ? null : path(args[2]);
        Producer.produce(path(args[1]), sources, path(args[3]),
            Arrays.stream(args).skip(4).map(Rote::path).toList());
      }
      case "query" -> {
        if (args.length != 5) throw new IllegalArgumentException(USAGE);
        var operation = switch (args[3]) {
          case "declaration" -> ReleaseIndex.Operation.DECLARATION;
          case "prefix" -> ReleaseIndex.Operation.PREFIX;
          case "references" -> ReleaseIndex.Operation.REFERENCES;
          default -> throw new IllegalArgumentException(USAGE);
        };
        out.println(ReleaseIndex.open(path(args[1]), path(args[2])).query(operation, args[4]));
      }
      case "workspace" -> {
        if (args.length != 9) throw new IllegalArgumentException(USAGE);
        var reader = new WorkspaceNavigation(path(args[1]), java.net.URI.create(args[2]), args[3], path(args[4]));
        boolean usages = switch (args[8]) {
          case "definition", "index", "docs" -> false;
          case "usages" -> true;
          default -> throw new IllegalArgumentException(USAGE);
        };
        String input = Path.of(args[5]).isAbsolute() ? reader.relative(Path.of(args[5])) : args[5];
        var result = reader.lookup(input, Integer.parseInt(args[6]), Integer.parseInt(args[7]), usages);
        for (var hit : result.getAsJsonArray("usages")) reader.verifySource(hit.getAsJsonObject().get("file").getAsString());
        if (result.getAsJsonObject("definition").has("source")) {
          String file = result.getAsJsonObject("definition").getAsJsonObject("source")
            .getAsJsonObject("span").get("file").getAsString();
          if (args[8].equals("docs")) result.addProperty("docs", reader.documentation(file, result.get("target").getAsString()));
          if (usages || args[8].equals("definition")) result.addProperty("sourcePath", reader.verifySource(file).toString());
        } else if (args[8].equals("docs")) throw new IOException("No documentation attachment");
        result.addProperty("manifest", args[3]);
        out.println(result);
      }
      case "navigate" -> {
        if (args.length < 6 || args.length % 2 != 0) throw new IllegalArgumentException(USAGE);
        int line = Integer.parseInt(args[2]);
        int column = Integer.parseInt(args[3]);
        List<ReleaseIndex> releases = new ArrayList<>();
        for (int i = 4; i < args.length; i += 2) releases.add(ReleaseIndex.open(path(args[i]), path(args[i + 1])));
        out.println(ReleaseIndex.navigate(releases, args[1], line, column));
      }
      case "closure-references" -> {
        requirePairs(args);
        List<String> closure = new ArrayList<>();
        for (int i = 2; i < args.length; i += 2) closure.add(Archives.digest(path(args[i])));
        ReleaseIndex.checkDistinct(closure);
        JsonArray answer = new JsonArray();
        for (int i = 0; i < closure.size(); i++) {
          ReleaseIndex bundle = ReleaseIndex.open(path(args[2 + 2 * i]), path(args[3 + 2 * i]));
          bundle.checkBinding(closure, i);
          answer.addAll(bundle.query(ReleaseIndex.Operation.REFERENCES, args[1]));
        }
        out.println(answer);
      }
      case "stub" -> {
        if (args.length != 4) throw new IllegalArgumentException(USAGE);
        byte[] stub = ReleaseIndex.readStub(path(args[1]), path(args[2]));
        Path dest = path(args[3]);
        Path tmp = Files.createTempFile(dest.getParent(), ".abi-", ".tmp");
        try {
          Files.write(tmp, stub);
          Archives.checkClasspathJar(tmp);
          Files.move(tmp, dest, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } finally { Files.deleteIfExists(tmp); }
      }
      case "own" -> {
        requirePairs(args);
        Path work = Files.createTempDirectory("rote-own-");
        try {
          List<Path> cp = new ArrayList<>();
          for (int i = 2; i < args.length; i += 2) {
            Path stub = work.resolve("abi-" + i + ".jar");
            Files.write(stub, ReleaseIndex.readStub(path(args[i]), path(args[i + 1])));
            Archives.checkClasspathJar(stub);
            cp.add(stub);
          }
          Path root = path(args[1]);
          List<Path> java = Producer.javaSources(root);
          if (java.isEmpty()) throw new IOException("No Java source files");
          Path decls = work.resolve("declarations.tsv");
          Producer.compile(root, java, cp, work, decls, true);
          Files.copy(decls, out);
        } finally { Archives.clean(work); }
      }
      default -> throw new IllegalArgumentException(USAGE);
    }
  }

  private static void requirePairs(String[] args) {
    if (args.length < 4 || args.length % 2 != 0) throw new IllegalArgumentException(USAGE);
  }

  private Rote() {}
}
