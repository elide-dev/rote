import { greet, Widget } from "alpha";
import type { Options } from "alpha";

export const opts: Options = { loud: true };
export function run(): string {
  const w = new Widget();
  w.render(greet("x"));
  return betaGlobal.version;
}
