package rote17.index;

import com.intellij.openapi.fileEditor.FileDocumentManager;
import com.intellij.openapi.vfs.VirtualFile;
import com.intellij.psi.impl.cache.impl.id.IdIndexEntry;
import com.intellij.psi.search.GlobalSearchScope;
import com.intellij.util.Processor;
import com.intellij.util.indexing.*;
import com.intellij.util.indexing.impl.InputData;
import com.intellij.util.indexing.impl.InputDataDiffBuilder;
import com.intellij.util.indexing.impl.UpdateData;
import com.intellij.util.indexing.impl.ValueContainerImpl;
import com.intellij.util.indexing.impl.ValueContainerProcessor;
import it.unimi.dsi.fastutil.ints.Int2IntOpenHashMap;

import java.util.HashMap;
import java.util.Map;

/** Joins snapshot postings to live VFS IDs and serves them under the stock IdIndex ID. */
final class RoteIdIndex<D> implements FileBasedIndexInfrastructureExtensionUpdatableIndex<IdIndexEntry, Integer, FileContent, D> {
  private final RoteInfrastructure owner;
  private final UpdatableIndex<IdIndexEntry, Integer, FileContent, D> base;
  private final Map<Integer, Map<IdIndexEntry, Integer>> byFile = new HashMap<>();
  private final Map<IdIndexEntry, Int2IntOpenHashMap> byWord = new HashMap<>();
  private final Object[] fileWriteLocks = new Object[64];

  RoteIdIndex(RoteInfrastructure owner, UpdatableIndex<IdIndexEntry, Integer, FileContent, D> base) {
    this.owner = owner;
    this.base = base;
    for (int i = 0; i < fileWriteLocks.length; i++) fileWriteLocks[i] = new Object();
  }

  private Object fileWriteLock(int id) { return fileWriteLocks[id & (fileWriteLocks.length - 1)]; }

  // Never call platform code while holding this monitor. Query callbacks may reenter the index.
  private synchronized void attach(int id, Map<IdIndexEntry, Integer> row) {
    detach(id);
    byFile.put(id, row);
    row.forEach((word, mask) -> byWord.computeIfAbsent(word, unused -> new Int2IntOpenHashMap(2))
        .put(id, mask.intValue()));
    RoteInfrastructure.imported(id);
  }

  private synchronized void detach(int id) {
    var previous = byFile.remove(id);
    if (previous == null) return;
    for (var word : previous.keySet()) {
      var postings = byWord.get(word);
      postings.remove(id);
      if (postings.isEmpty()) byWord.remove(word);
    }
  }

  synchronized boolean isServing(int id) { return byFile.containsKey(id); }
  synchronized void dropAll() {
    byFile.clear();
    byWord.clear();
  }

  StorageUpdate importUpdate(int id, VirtualFile file, long stamp, Map<IdIndexEntry, Integer> row) {
    // Keep a durable forward + inverted copy so disabling the plugin, reopening a warm cache
    // without a snapshot, or applying an unsaved document diff preserves native semantics.
    var persist = base.prepareUpdate(id, new InputData<>(row));
    return () -> {
      synchronized (fileWriteLock(id)) {
        if (!file.isValid() || file.getModificationStamp() != stamp
            || FileDocumentManager.getInstance().isFileModified(file)) return false;
        if (!persist.update()) return false;
        attach(id, row);
        return true;
      }
    };
  }

  @Override public <E extends Exception> boolean withData(IdIndexEntry word,
      ValueContainerProcessor<Integer, E> processor) throws StorageException, E {
    Int2IntOpenHashMap hits;
    synchronized (this) {
      var current = byWord.get(word);
      hits = current == null ? null : current.clone();
    }
    if (hits == null) return base.withData(word, processor);

    var supplied = ValueContainerImpl.<Integer>createNewValueContainer();
    for (var hit : hits.int2IntEntrySet()) supplied.addValue(hit.getIntKey(), hit.getIntValue());
    RoteInfrastructure.LIVE_READS.increment();
    if (!processor.process(supplied)) return false;

    return base.withData(word, nativeData -> {
      var remainder = ValueContainerImpl.<Integer>createNewValueContainer();
      nativeData.forEach((fileId, mask) -> {
        if (!hits.containsKey(fileId)) remainder.addValue(fileId, mask);
        return true;
      });
      return remainder.size() == 0 || processor.process(remainder);
    });
  }

  @Override public Map<IdIndexEntry, Integer> getIndexedFileData(int id) throws StorageException {
    Map<IdIndexEntry, Integer> row;
    synchronized (this) { row = byFile.get(id); }
    return row == null ? base.getIndexedFileData(id) : row;
  }

  @Override public IndexInfrastructureExtensionUpdate mapInputAndPrepareUpdate(int id, FileContent content) {
    if (content instanceof FileContentImpl fc && !fc.isTransientContent()) {
      long stamp = content.getFile().getModificationStamp();
      var row = owner.lookup(content, () -> {
        byte[] physical = content.getFile().contentsToByteArray(false);
        // FileContent may have an in-memory text substitution. Its normalized text is
        // suitable for comparison, while the snapshot digest must cover the original bytes.
        var expected = FileContentImpl.createByContent(content.getFile(), physical);
        return CharSequence.compare(expected.getContentAsText(), content.getContentAsText()) == 0
            ? physical : null;
      });
      if (row != null) return new IndexInfrastructureExtensionUpdate(
          importUpdate(id, content.getFile(), stamp, row), true);
    }
    // Covers deletions, modified source, and unsaved editor buffers. The native forward copy
    // includes the previous map, so IDEA can remove old words before exposing the edited ones.
    return new IndexInfrastructureExtensionUpdate(nativeUpdate(id, base.mapInputAndPrepareUpdate(id, content)), false);
  }

  private StorageUpdate nativeUpdate(int id, StorageUpdate update) {
    return () -> {
      synchronized (fileWriteLock(id)) {
        detach(id);
        return update.update();
      }
    };
  }
  @Override public StorageUpdate prepareUpdate(int id, InputData<IdIndexEntry, Integer> data) {
    return nativeUpdate(id, base.prepareUpdate(id, data));
  }
  @Override public void updateWith(UpdateData<IdIndexEntry, Integer> data) throws StorageException {
    synchronized (fileWriteLock(data.inputId())) {
      detach(data.inputId());
      base.updateWith(data);
    }
  }
  @Override public void invalidateIndexedStateForFile(int id) {
    detach(id);
    base.invalidateIndexedStateForFile(id);
  }
  @Override public void setUnindexedStateForFile(int id) {
    // The bundled outer Shared Indexes wrapper calls this immediately after any scanner
    // import to change its metadata stamp. Actual data removal goes through a null input.
    base.setUnindexedStateForFile(id);
  }
  @Override public void setIndexedStateForFile(int id, IndexedFile file, boolean provided) {
    // For our mirrored files the base owns a complete durable row. Preserve the previous
    // provider's own shared-index flag for other files (including the bundled JDK).
    base.setIndexedStateForFile(id, file, provided && !isServing(id));
  }
  @Override public void setIndexedStateForFileOnFileIndexMetaData(int id, D data, boolean provided) {
    base.setIndexedStateForFileOnFileIndexMetaData(id, data, provided && !isServing(id));
  }
  @Override public boolean processAllKeys(Processor<? super IdIndexEntry> processor,
      GlobalSearchScope scope, IdFilter filter) throws StorageException {
    // The durable mirror lets native key enumeration cover both sources in one pass.
    return base.processAllKeys(processor, scope, filter);
  }
  @Override public void removeTransientDataForFile(int id) {
    detach(id);
    base.removeTransientDataForFile(id);
  }
  @Override public void removeTransientDataForKeys(int id, InputDataDiffBuilder<IdIndexEntry, Integer> diff) {
    detach(id);
    base.removeTransientDataForKeys(id, diff);
  }

  @Override public UpdatableIndex<IdIndexEntry, Integer, FileContent, D> getBaseIndex() { return base; }
  @Override public D getFileIndexMetaData(IndexedFile file) { return base.getFileIndexMetaData(file); }
  @Override public FileIndexingStateWithExplanation getIndexingStateForFile(int id, IndexedFile file) {
    return base.getIndexingStateForFile(id, file);
  }
  @Override public long getModificationStamp() { return base.getModificationStamp(); }
  @Override public IndexExtension<IdIndexEntry, Integer, FileContent> getExtension() { return base.getExtension(); }
  @Override public void setBufferingEnabled(boolean enabled) { base.setBufferingEnabled(enabled); }
  @Override public void cleanupMemoryStorage() { base.cleanupMemoryStorage(); }
  @Override public boolean isDirty() { return base.isDirty(); }
  @Override public boolean canUpdate() { return base.canUpdate(); }
  @Override public void flush() throws StorageException { base.flush(); }
  @Override public void clear() throws StorageException { dropAll(); base.clear(); }
  @Override public void dispose() { dropAll(); base.dispose(); }
  @Override public void cleanupForNextTest() { dropAll(); base.cleanupForNextTest(); }
}
