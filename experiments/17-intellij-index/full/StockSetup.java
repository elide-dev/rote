package rote17.index;

import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.application.WriteAction;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.projectRoots.JavaSdk;
import com.intellij.openapi.projectRoots.ProjectJdkTable;
import com.intellij.openapi.roots.ProjectRootManager;
import com.intellij.openapi.startup.StartupActivity;

/** Register the pinned compilation SDK in the disposable stock profile. */
public final class StockSetup implements StartupActivity.DumbAware {
  public void runActivity(Project project) {
    ApplicationManager.getApplication().invokeLater(() -> WriteAction.run(() -> {
      var roots = ProjectRootManager.getInstance(project);
      if (roots.getProjectSdk() == null) {
        var sdk = JavaSdk.getInstance().createJdk("rote17-probe-jdk", System.getProperty("rote17.platformHome"), false);
        ProjectJdkTable.getInstance().addJdk(sdk);
        roots.setProjectSdk(sdk);
      }
    }));
  }
}
