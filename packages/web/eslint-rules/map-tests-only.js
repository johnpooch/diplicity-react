import path from "node:path";

const TEST_FILE = /\.(test|spec)\.tsx?$/;
const ALLOWED_DIRECTORIES = [
  "src/components/GameMapCanvas/",
  "src/components/InteractiveMap/",
  "eslint-rules/",
];

const relativePath = context =>
  path.relative(context.cwd, context.filename).split(path.sep).join("/");

export default {
  meta: {
    type: "problem",
    docs: {
      description: "Disallow frontend tests outside the map folders",
    },
    schema: [],
    messages: {
      mapTestsOnly:
        "Frontend tests are only allowed for map logic in src/components/GameMapCanvas/ and src/components/InteractiveMap/. Delete this file. Do not move code into a map folder to test it, and do not add it to eslint-suppressions.json.",
    },
  },
  create(context) {
    const filename = relativePath(context);
    if (
      !TEST_FILE.test(filename) ||
      ALLOWED_DIRECTORIES.some(directory => filename.startsWith(directory))
    ) {
      return {};
    }
    return {
      Program(node) {
        context.report({ node, messageId: "mapTestsOnly" });
      },
    };
  },
};
