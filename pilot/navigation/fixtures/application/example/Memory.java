package example;

public final class Memory {
  public long malloc(int size) {
    return WordFactory.unsigned(size);
  }

  public long calloc(int size) {
    return WordFactory.unsigned(size);
  }
}
