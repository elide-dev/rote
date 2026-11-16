use dep::{WalkBuilder, Ext, Point, Mode};
fn main() {
    let mut b = WalkBuilder::new();
    b.threads(3);
    let _ = "x".ext();
    "y".req();
    let p = Point { x: 1 };
    let _ = p.x;
    let _m = Mode::Fast;
}
