package example;

public final class WordFactory {
  public static long unsigned(long value) {
    return value;
  }

  public static long unsigned(int value) {
    return Integer.toUnsignedLong(value);
  }
}
