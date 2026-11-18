import java.lang.module.ModuleFinder;

/** Contents of the descriptors in the pinned system-image view. */
public class PlatformModules {
    public static void main(String[] args) {
        for (var reference : ModuleFinder.ofSystem().findAll()) {
            var d = reference.descriptor();
            System.out.println(d.name() + "\tmodule\t" + d.name());
            for (var item : d.requires()) System.out.println(d.name() + "\trequires\t" + item);
            for (var item : d.exports()) System.out.println(d.name() + "\texports\t" + item);
            for (var item : d.opens()) System.out.println(d.name() + "\topens\t" + item);
            for (var item : d.uses()) System.out.println(d.name() + "\tuses\t" + item);
            for (var item : d.provides()) System.out.println(d.name() + "\tprovides\t" + item);
        }
    }
}
