package rote17.capture;

import com.sun.source.util.JavacTask;
import com.sun.source.util.Plugin;
import rote.jvm.RoteIndex;

/** Pass paths intact, including spaces that javac would split inside -Xplugin. */
public final class MxListener implements Plugin {
    public String getName() { return "RoteMx"; }

    public void init(JavacTask task, String... args) {
        new RoteIndex().init(task, "root=" + System.getenv("ROTE_CHECKOUT"),
                "out=" + System.getenv("ROTE_REFERENCES"), "declarations");
    }
}
