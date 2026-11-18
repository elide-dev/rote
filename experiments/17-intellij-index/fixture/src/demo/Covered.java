package demo;

class Covered {
    int beforeRoteEdit; // roteCommentToken
    String text = "roteStringToken";
    void call() {
        Calls.select(1, 2);
        Calls.select(1, 2, 3);
    }
}
