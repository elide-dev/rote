package rote.workspace;

import java.io.IOException;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Resident spelling filter. Only javac attribution can turn a candidate into a reference. */
final class WorkspaceCandidates {
  @FunctionalInterface
  interface Reader {
    String read(Path file) throws IOException;
  }

  private final Map<Path, int[]> fingerprints = new HashMap<>();

  void invalidate(Path file) {
    fingerprints.remove(file);
  }

  List<Path> find(String name, Collection<Path> files, Reader reader) throws IOException {
    int hash = name.hashCode();
    var matches = new ArrayList<Path>();
    for (Path file : files) {
      Workspace.checkCancelled();
      int[] hashes = fingerprints.get(file);
      if (hashes == null) {
        hashes = identifierHashes(reader.read(file));
        fingerprints.put(file, hashes);
      }
      if (Arrays.binarySearch(hashes, hash) >= 0) matches.add(file);
    }
    return matches;
  }

  private static int[] identifierHashes(String source) {
    if (source.contains("\\u")) source = translateUnicodeEscapes(source);
    int[] values = new int[128];
    int size = 0;
    for (int i = 0; i < source.length(); ) {
      int cp = source.codePointAt(i);
      if (!Character.isJavaIdentifierStart(cp)) {
        i += Character.charCount(cp);
        continue;
      }
      int hash = 0;
      do {
        int next = i + Character.charCount(cp);
        // Java identifier equality ignores ignorable code points. Hash the UTF-16
        // representation of the rest exactly as String.hashCode does.
        if (!Character.isIdentifierIgnorable(cp)) {
          for (int j = i; j < next; j++) hash = 31 * hash + source.charAt(j);
        }
        i = next;
        if (i == source.length()) break;
        cp = source.codePointAt(i);
      } while (Character.isJavaIdentifierPart(cp));
      if (size == values.length) values = Arrays.copyOf(values, size * 2);
      values[size++] = hash;
    }
    Arrays.sort(values, 0, size);
    int unique = 0;
    for (int i = 0; i < size; i++) {
      if (unique == 0 || values[unique - 1] != values[i]) values[unique++] = values[i];
    }
    return Arrays.copyOf(values, unique);
  }

  // JLS 3.3. Whether a backslash starts an escape depends on the preceding
  // translated backslashes, including whether the last came from an escape.
  private static String translateUnicodeEscapes(String raw) {
    var translated = new StringBuilder(raw.length());
    int backslashes = 0;
    boolean previousEscape = false;
    for (int i = 0; i < raw.length(); ) {
      char c = raw.charAt(i++);
      boolean escape = false;
      if (c == '\\' && (previousEscape || backslashes % 2 == 0)) {
        int digits = i;
        while (digits < raw.length() && raw.charAt(digits) == 'u') digits++;
        if (digits > i && digits + 4 <= raw.length()) {
          try {
            c = (char) Integer.parseUnsignedInt(raw, digits, digits + 4, 16);
            i = digits + 4;
            escape = true;
          } catch (NumberFormatException ignored) {
            // Leave malformed input to javac.
          }
        }
      }
      translated.append(c);
      backslashes = c == '\\' ? backslashes + 1 : 0;
      previousEscape = escape;
    }
    return translated.toString();
  }
}
