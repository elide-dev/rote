package rote17.index;

import com.intellij.ide.highlighter.JavaFileType;
import com.intellij.openapi.diagnostic.Logger;
import com.intellij.openapi.fileEditor.FileDocumentManager;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.util.Key;
import com.intellij.openapi.vfs.VirtualFile;
import com.intellij.openapi.vfs.VirtualFileWithId;
import com.intellij.psi.impl.cache.impl.id.IdIndex;
import com.intellij.psi.impl.cache.impl.id.IdIndexEntry;
import com.intellij.psi.stubs.StubIndexKey;
import com.intellij.util.indexing.FileBasedIndex;
import com.intellij.util.indexing.FileBasedIndexExtension;
import com.intellij.util.indexing.FileBasedIndexImpl;
import com.intellij.util.indexing.FileBasedIndexInfrastructureExtension;
import com.intellij.util.indexing.FileContent;
import com.intellij.util.indexing.ID;
import com.intellij.util.indexing.IndexedFile;
import com.intellij.util.indexing.UpdatableIndex;
import com.intellij.util.indexing.impl.storage.TransientFileContentIndex;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.LongAdder;

/** Supplies the built-in Java word index from an explicitly selected local projection. */
public final class RoteInfrastructure implements FileBasedIndexInfrastructureExtension {
  private static final Logger LOG = Logger.getInstance(RoteInfrastructure.class);
  private static final Set<Integer> IMPORTED = ConcurrentHashMap.newKeySet();
  static final LongAdder LIVE_READS = new LongAdder();
  private static final LongAdder SCANNER_IMPORTS = new LongAdder();
  private final Key<Boolean> enrolledProject = Key.create("rote17.idIndex.project");

  private Path root;
  private Path snapshotPath;
  private volatile RoteSnapshot snapshot;
  private volatile boolean loadAttempted;
  private volatile RoteIdIndex<?> index;

  @Override public InitializationResult initialize(String layout) {
    String project = System.getProperty("rote17.project");
    String source = System.getProperty("rote17.snapshot");
    if (project != null && source != null) {
      try {
        Path selectedRoot = Path.of(project).toRealPath();
        Path selectedSnapshot = Path.of(source).toAbsolutePath();
        if (!Files.isDirectory(selectedRoot)) throw new IOException("Project root is not a directory: " + selectedRoot);
        snapshotPath = selectedSnapshot;
        root = selectedRoot;
      } catch (IOException | IllegalArgumentException e) {
        LOG.warn("Cannot configure the Rote IdIndex projection", e);
      }
    }
    return InitializationResult.SUCCESSFULLY;
  }

  @Override public void attachData(Project project) {
    if (root == null || project.getBasePath() == null || Boolean.TRUE.equals(project.getUserData(enrolledProject))) return;
    synchronized (this) {
      try {
        if (!Files.isSameFile(root, Path.of(project.getBasePath()))) return;
        if (!loadAttempted) {
          loadAttempted = true;
          snapshot = RoteSnapshot.open(snapshotPath);
          LOG.info("Attached Rote IdIndex projection " + snapshotPath + " to " + root);
        }
        if (snapshot != null) project.putUserData(enrolledProject, true);
      } catch (IOException | IllegalArgumentException e) {
        LOG.warn("Cannot attach the Rote IdIndex projection", e);
      }
    }
  }

  @Override @SuppressWarnings({"unchecked", "rawtypes"})
  public <K, V> UpdatableIndex<K, V, FileContent, ?> combineIndex(
      FileBasedIndexExtension<K, V> extension, UpdatableIndex<K, V, FileContent, ?> base) {
    if (root == null || !IdIndex.NAME.equals(extension.getName())) return null;
    if (!(base instanceof TransientFileContentIndex)) {
      LOG.warn("Rote requires the pinned IdIndex storage before other infrastructure wrappers");
      return null;
    }
    RoteIdIndex<?> wrapped = new RoteIdIndex<>(this, (UpdatableIndex) base);
    index = wrapped;
    return (UpdatableIndex) wrapped; // IdIndex.NAME fixes K and V to IdIndexEntry and Integer.
  }

  @Override public FileIndexingStatusProcessor createFileIndexingStatusProcessor(Project project) {
    attachData(project);
    if (!Boolean.TRUE.equals(project.getUserData(enrolledProject))) return null;
    return new FileIndexingStatusProcessor() {
      @Override public boolean shouldProcessUpToDateFiles() { return false; }
      @Override public boolean processUpToDateFile(IndexedFile file, int id, ID<?, ?> key) { return true; }

      @Override public boolean tryIndexFileWithoutContent(IndexedFile file, int id, ID<?, ?> key) {
        RoteIdIndex<?> wrapped = index;
        if (wrapped == null || !IdIndex.NAME.equals(key)) return false;
        long stamp = file.getFile().getModificationStamp();
        Map<IdIndexEntry, Integer> values = lookup(file, () -> file.getFile().contentsToByteArray(false));
        if (values == null) return false;
        // Share IDEA's storage guard with unsaved-document updates. The scanner already runs
        // this hook in a non-cancellable section. A true result lets it skip the Java mapper.
        boolean applied = ((FileBasedIndexImpl) FileBasedIndex.getInstance())
            .runUpdate(false, wrapped.importUpdate(id, file.getFile(), stamp, values));
        if (applied) SCANNER_IMPORTS.increment();
        return applied;
      }

      @Override public boolean hasIndexForFile(VirtualFile file, int id, FileBasedIndexExtension<?, ?> ext) {
        RoteIdIndex<?> wrapped = index;
        return wrapped != null && IdIndex.NAME.equals(ext.getName()) && wrapped.isServing(id);
      }
    };
  }

  @FunctionalInterface interface SourceBytes { byte[] get() throws IOException; }

  Map<IdIndexEntry, Integer> lookup(IndexedFile input, SourceBytes bytes) {
    RoteSnapshot store = snapshot;
    VirtualFile file = input.getFile();
    Project project = input.getProject();
    if (store == null || project == null || !Boolean.TRUE.equals(project.getUserData(enrolledProject))
        || !file.isInLocalFileSystem() || input.getFileType() != JavaFileType.INSTANCE) return null;
    Path path = file.toNioPath();
    if (!path.startsWith(root)) return null;
    String relative = root.relativize(path).toString().replace(path.getFileSystem().getSeparator(), "/");
    if (!store.contains(relative) || !StandardCharsets.UTF_8.equals(file.getCharset())
        || FileDocumentManager.getInstance().isFileModified(file)) return null;
    try {
      byte[] physical = bytes.get();
      return physical == null ? null : store.lookup(relative, physical);
    } catch (IOException e) {
      LOG.warn("Cannot read Rote IdIndex row for " + relative, e);
      return null;
    }
  }

  static void imported(int fileId) { IMPORTED.add(fileId); }
  public static boolean wasImported(VirtualFile file) {
    return file instanceof VirtualFileWithId f && IMPORTED.contains(f.getId());
  }
  public static long importedFiles() { return IMPORTED.size(); }
  public static long scannerImports() { return SCANNER_IMPORTS.sum(); }
  public static long liveReads() { return LIVE_READS.sum(); }

  @Override public void resetPersistentState() {
    RoteIdIndex<?> wrapped = index;
    if (wrapped != null) wrapped.dropAll();
  }
  @Override public void resetPersistentState(ID<?, ?> key) {
    if (IdIndex.NAME.equals(key)) resetPersistentState();
  }
  @Override public void onFileBasedIndexVersionChanged(ID<?, ?> key) { resetPersistentState(key); }
  @Override public void onStubIndexVersionChanged(StubIndexKey<?, ?> key) {}
  @Override public void shutdown() {
    resetPersistentState();
    index = null;
    snapshot = null;
    loadAttempted = false;
    root = null;
    snapshotPath = null;
    IMPORTED.clear();
    LIVE_READS.reset();
    SCANNER_IMPORTS.reset();
  }
  @Override public int getVersion() { return 1; }
}
