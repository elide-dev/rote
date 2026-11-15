package fx;

import java.util.List;

/** Doc for Outer. */
public class Outer<T extends Comparable<T>> {
    /** A constant. */
    public static final int LIMIT = 3;

    protected String name;

    /** Builds one. */
    public Outer(String name) {
        this.name = name;
    }

    /** Returns the larger. */
    public T max(T a, T b) {
        return a.compareTo(b) >= 0 ? a : b;
    }

    private void hidden() {}

    /** An inner class. */
    public class Inner {
        public Inner(int x) {}
    }

    public static class Nested {
        public void run(String... args) {
            int n = args.length;
            List<String> l = List.of(args);
            System.out.println(n + l.size() + fx.internal.Impl.twice(n));
        }
    }

    public interface Api {
        void call();
    }
}
