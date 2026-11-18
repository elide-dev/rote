package rote.workspace;

import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

/** Candidate hashes may add work on collision, but must never hide a spelling. */
public final class WorkspaceCandidatesTest {
  public static void main(String[] args) throws Exception {
    var index = new WorkspaceCandidates();
    var first = Path.of("A.java");
    var second = Path.of("B.java");
    var files = List.of(first, second);
    var reads = new AtomicInteger();
    String escape = "\\" + "u0061";
    String supplementary = Character.toString(0x10400) + "Value";
    var contents =
        Map.of(
            first,
            "int p" + escape + "th; int " + supplementary + "; int Aa;",
            second,
            "int other; int BB;");
    WorkspaceCandidates.Reader reader =
        path -> {
          reads.incrementAndGet();
          return contents.get(path);
        };
    check(index.find("path", files, reader).equals(List.of(first)), "escaped identifier");
    check(
        index.find(supplementary, files, reader).equals(List.of(first)),
        "supplementary identifier");
    check(index.find("Aa", files, reader).equals(files), "hash collision must preserve candidates");
    check(index.find("oth", files, reader).isEmpty(), "partial identifier");
    check(reads.get() == files.size(), "new searches should reuse the workspace spelling index");
    index.invalidate(first);
    check(
        index
            .find(
                "renamed",
                files,
                path -> {
                  check(path.equals(first), "only the invalidated file should be read");
                  return "int renamed;";
                })
            .equals(List.of(first)),
        "replacement buffer");
    check(index.find("path", files, reader).isEmpty(), "stale identifier after replacement");
  }

  private static void check(boolean condition, String message) {
    if (!condition) throw new AssertionError(message);
  }
}
