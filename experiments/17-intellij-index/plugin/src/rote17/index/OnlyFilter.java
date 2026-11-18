package rote17.index;
import com.intellij.openapi.vfs.VirtualFile;
import com.intellij.util.indexing.GlobalIndexFilter;
import com.intellij.util.indexing.IndexId;

/** Reject all file-based indexing in the dedicated, disposable Rote-only IDE profile. */
public final class OnlyFilter implements GlobalIndexFilter {
  public boolean affectsIndex(IndexId<?, ?> id) { return Boolean.getBoolean("idea.skip.indices.initialization") && System.getProperty("rote17.checkout") != null; }
  public boolean isExcludedFromIndex(VirtualFile file, IndexId<?, ?> id) { return affectsIndex(id); }
  public int getVersion() { return 1; }
}
