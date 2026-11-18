package rote.workspace;

import com.google.gson.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/** Ordered JSON-lines transport between the editor extension and its private Java worker. */
public final class Main {
  private static final Gson GSON = new Gson();

  public static void main(String[] args) throws IOException {
    if (args.length != 1)
      throw new IllegalArgumentException("Usage: java -jar server.jar WORKSPACE_ROOT");
    var workspace = new Workspace(Path.of(args[0]));
    var out = new PrintWriter(System.out, true, StandardCharsets.UTF_8);
    out.println(GSON.toJson(Map.of("event", "ready", "files", workspace.files.size())));
    var in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
    var pending = new ConcurrentHashMap<JsonElement, AtomicBoolean>();
    // All source and query operations run in arrival order. Cancellation alone can bypass
    // that queue, so a later edit need not wait for a cancelled whole-workspace search.
    try (var worker = Executors.newSingleThreadExecutor()) {
      for (String line; (line = in.readLine()) != null; ) {
        try {
          JsonObject request = JsonParser.parseString(line).getAsJsonObject();
          String method = request.get("method").getAsString();
          JsonElement id = request.get("id");
          if (method.equals("cancel")) {
            if (id != null) {
              var active = pending.get(id);
              if (active != null) active.set(true);
            }
            continue;
          }
          AtomicBoolean cancelled = new AtomicBoolean();
          if (id != null) pending.put(id, cancelled);
          worker.execute(() -> {
            Workspace.cancellation.set(cancelled::get);
            try {
              String file = request.get("file").getAsString();
              switch (method) {
                case "change", "close", "refresh" ->
                    workspace.update(
                        method,
                        file,
                        method.equals("change") ? request.get("text").getAsString() : null);
                case "references", "definition" -> {
                  var answer =
                      workspace.query(
                          method,
                          file,
                          request.get("line").getAsInt(),
                          request.get("character").getAsInt(),
                          request.has("includeDeclaration")
                              && request.get("includeDeclaration").getAsBoolean());
                  JsonObject reply = GSON.toJsonTree(answer).getAsJsonObject();
                  reply.add("id", id);
                  out.println(GSON.toJson(reply));
                }
                default -> throw new IllegalArgumentException("Unknown request: " + method);
              }
            } catch (Exception ex) {
              String message = ex.getMessage() == null ? ex.toString() : ex.getMessage();
              if (!cancelled.get()) System.err.println("Rote workspace: " + message);
              if (id != null) {
                JsonObject reply = new JsonObject();
                reply.add("id", id);
                reply.add("locations", new JsonArray());
                reply.addProperty("complete", false);
                reply.addProperty("message", message);
                out.println(GSON.toJson(reply));
              }
            } finally {
              if (id != null) pending.remove(id, cancelled);
              Workspace.cancellation.remove();
            }
          });
        } catch (RuntimeException e) {
          System.err.println("Invalid workspace request: " + e.getMessage());
        }
      }
    }
  }

  private Main() {}
}
