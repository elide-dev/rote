package rote.workspace;

import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** javac source offsets and VS Code coordinates both count UTF-16 code units. */
final class SourceText {
  final Path file;
  final String value;
  private final int[] starts;

  SourceText(Path file, String value) {
    this.file = file;
    this.value = value;
    List<Integer> lines = new ArrayList<>();
    lines.add(0);
    for (int i = 0; i < value.length(); i++) {
      char c = value.charAt(i);
      if (c == '\r' && i + 1 < value.length() && value.charAt(i + 1) == '\n') i++;
      if (c == '\n' || c == '\r') lines.add(i + 1);
    }
    starts = lines.stream().mapToInt(Integer::intValue).toArray();
  }

  int offset(int line, int character) {
    if (line < 0 || line >= starts.length || character < 0) return -1;
    int end = line + 1 < starts.length ? starts[line + 1] : value.length();
    if (line + 1 < starts.length) {
      if (value.charAt(end - 1) == '\n') end--;
      if (end > starts[line] && value.charAt(end - 1) == '\r') end--;
    }
    return character <= end - starts[line] ? starts[line] + character : -1;
  }

  record Location(String file, int line, int character, int endLine, int endCharacter) {}

  Location location(Path root, int start, int end) {
    int line = Arrays.binarySearch(starts, start);
    if (line < 0) line = -line - 2;
    int endLine = Arrays.binarySearch(starts, end);
    if (endLine < 0) endLine = -endLine - 2;
    return new Location(
        root.relativize(file).toString().replace('\\', '/'),
        line,
        start - starts[line],
        endLine,
        end - starts[endLine]);
  }

  // Lex only the declaration header. javac gives the span of a declaration including modifiers
  // and body, while the editor needs the span of the identifier. Never guess in escaped headers.
  int declarationName(int start, int end, String name, String kind) {
    if (start < 0 || end < start || end > value.length()) return -1;
    String previous = "";
    int answer = -1;
    int nesting = 0;
    for (int p = start; p < end; ) {
      int next = skipTrivia(p, end);
      if (next >= end) break;
      p = next;
      int ch = value.codePointAt(p);
      if (ch == '\\') return -1;
      if (ch == '"' || ch == '\'') {
        char quote = (char) ch;
        for (p++; p < end; ) {
          char c = value.charAt(p++);
          if (c == '\\' && p < end) p++;
          else if (c == quote) break;
        }
        previous = "";
        continue;
      }
      if (!Character.isJavaIdentifierStart(ch)) {
        if (ch == '(' || (kind.equals("field") && ch == '{')) nesting++;
        if (ch == ')' || (kind.equals("field") && ch == '}')) nesting--;
        if (nesting == 0 && (ch == ';' || (!kind.equals("field") && (ch == '{' || ch == '='))))
          break;
        previous = String.valueOf((char) ch);
        p += Character.charCount(ch);
        continue;
      }
      int first = p;
      p += Character.charCount(ch);
      while (p < end && Character.isJavaIdentifierPart(value.codePointAt(p)))
        p += Character.charCount(value.codePointAt(p));
      String token = value.substring(first, p);
      if (nesting == 0 && token.equals(name)) {
        if (kind.equals("type")
            && List.of("class", "interface", "enum", "record").contains(previous)) return first;
        int after = skipTrivia(p, end);
        if (kind.equals("method")
            && !previous.equals("@")
            && !previous.equals(".")
            && after < end
            && value.charAt(after) == '(') return first;
        if (kind.equals("field") && !previous.equals("@")) answer = first;
      }
      previous = token;
    }
    return answer;
  }

  private int skipTrivia(int p, int end) {
    while (p < end) {
      if (Character.isWhitespace(value.charAt(p))) {
        p++;
        continue;
      }
      if (p + 1 >= end || value.charAt(p) != '/') break;
      char c = value.charAt(p + 1);
      if (c == '/') {
        p += 2;
        while (p < end && value.charAt(p) != '\n' && value.charAt(p) != '\r') p++;
      } else if (c == '*') {
        int stop = value.indexOf("*/", p + 2);
        p = stop < 0 ? end : Math.min(stop + 2, end);
      } else break;
    }
    return p;
  }
}
