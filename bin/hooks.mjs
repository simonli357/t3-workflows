import { execFileSync } from "node:child_process";

// Per-computer hooks in config.json are argument vectors, never shell strings.
// "t3w update --only NAME" and "t3w doctor --only NAME" skip package maintenance.
export function runHooks(settings, action, args, run = execFileSync) {
  const hooks = settings.hooks ?? {};
  const only = args.indexOf("--only");
  const names = only === -1 ? Object.keys(hooks) : [args[only + 1]];
  for (const name of names) {
    const argv = Object.hasOwn(hooks, name) && hooks[name]?.[action];
    if (argv === undefined && only === -1) continue;
    if (!name || !Array.isArray(argv) || !argv[0] || !argv.every((v) => typeof v === "string")) {
      throw new Error(`Expected a configured ${action} command for hook ${name ?? "--only"}.`);
    }
    run(argv[0] === "node" ? process.execPath : argv[0], argv.slice(1), { stdio: "inherit" });
  }
}
