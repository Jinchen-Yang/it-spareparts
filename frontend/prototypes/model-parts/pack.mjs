import { execFileSync } from "node:child_process";
import { cp, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { build } from "vite";

// 供独立部署的 itsp 通过本地锁文件安装同一组件。React、React DOM 和图标由宿主提供。
const root = fileURLToPath(new URL(".", import.meta.url));
const entry = join(root, "EmbeddedPage.tsx");
if (!process.argv[2]) throw new Error("请传入存放组件包的目录。");
const destination = resolve(process.argv[2]);
const staging = await mkdtemp(join(tmpdir(), "model-parts-package-"));
try {
  const bundle = await build({
    root, configFile: false, logLevel: "warn", esbuild: { jsx: "automatic" },
    build: {
      target: "es2020", write: false, minify: false,
      lib: { entry, formats: ["es"] },
      rollupOptions: { external: id => /^(?:react|react-dom|@ant-design\/icons)(?:\/|$)/.test(id) },
    },
  });
  const files = (Array.isArray(bundle) ? bundle : [bundle]).flatMap(output => output.output);
  if (files.length !== 1 || files[0].type !== "chunk") throw new Error("共享包应只有一个模块，样式仅注入组件。");
  await writeFile(join(staging, "index.js"), files[0].code);

  const config = ts.readConfigFile(join(root, "tsconfig.json"), ts.sys.readFile);
  if (config.error) throw new Error(ts.flattenDiagnosticMessageText(config.error.messageText, "\n"));
  const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, root);
  const program = ts.createProgram([entry], {
    ...parsed.options, noEmit: false, declaration: true, emitDeclarationOnly: true,
    rootDir: root, outDir: join(staging, "types"), tsBuildInfoFile: join(staging, "types.tsbuildinfo"),
  });
  const diagnostics = [...ts.getPreEmitDiagnostics(program), ...program.emit().diagnostics];
  if (diagnostics.length) throw new Error(ts.formatDiagnosticsWithColorAndContext(diagnostics, {
    getCanonicalFileName: name => name, getCurrentDirectory: () => root, getNewLine: () => "\n",
  }));

  await cp(join(root, "guide"), join(staging, "guide"), { recursive: true });
  await writeFile(join(staging, "package.json"), JSON.stringify({
    name: "@spareparts/model-parts-workbench", version: "3.2.0", private: true, type: "module",
    exports: { ".": { types: "./types/EmbeddedPage.d.ts", import: "./index.js" }, "./guide/*.webp": "./guide/*.webp" },
    files: ["index.js", "types", "guide/*.webp"], peerDependencies: { react: "^18.3.0", "react-dom": "^18.3.0", "@ant-design/icons": "^5.6.0" },
  }, null, 2) + "\n");
  await mkdir(destination, { recursive: true });
  execFileSync("npm", ["pack", "--ignore-scripts", "--silent", "--pack-destination", destination], { cwd: staging, stdio: "inherit" });
} finally {
  await rm(staging, { recursive: true, force: true });
}
