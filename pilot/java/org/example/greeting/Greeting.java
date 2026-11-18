package org.example.greeting;

/** A greeting supplied by the Rote pilot fixture. */
public final class Greeting {
    private Greeting() {}

    /** Returns a greeting for the named reader. */
    public static String hello(String name) {
        return "Hello, " + name;
    }
}
