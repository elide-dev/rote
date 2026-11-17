package rote15.prefs;

import java.util.HashMap;
import java.util.Map;
import java.util.prefs.AbstractPreferences;
import java.util.prefs.Preferences;
import java.util.prefs.PreferencesFactory;

/**
 * In-memory java.util.prefs for the benchmark IDE (-Djava.util.prefs.PreferencesFactory=...).
 * On macOS the default factory reads and writes the account-wide
 * ~/Library/Preferences/com.apple.java.util.prefs.plist whatever HOME or user.home say; that
 * plist can hold JetBrains Account tokens from other JetBrains tools. This keeps the IDE away
 * from it: nothing is read from or persisted to the account.
 */
public final class MemoryPreferencesFactory implements PreferencesFactory {
  private static final Preferences USER = new Node(null, "");
  private static final Preferences SYSTEM = new Node(null, "");

  public Preferences userRoot() { return USER; }
  public Preferences systemRoot() { return SYSTEM; }

  static final class Node extends AbstractPreferences {
    private final Map<String, String> values = new HashMap<>();
    private final Map<String, Node> kids = new HashMap<>();
    Node(Node parent, String name) { super(parent, name); }
    protected void putSpi(String k, String v) { values.put(k, v); }
    protected String getSpi(String k) { return values.get(k); }
    protected void removeSpi(String k) { values.remove(k); }
    protected void removeNodeSpi() { }
    protected String[] keysSpi() { return values.keySet().toArray(new String[0]); }
    protected String[] childrenNamesSpi() { return kids.keySet().toArray(new String[0]); }
    protected AbstractPreferences childSpi(String n) { return kids.computeIfAbsent(n, x -> new Node(this, x)); }
    protected void syncSpi() { }
    protected void flushSpi() { }
  }
}
