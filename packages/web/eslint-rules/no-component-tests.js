const COMPONENT_TEST_FILE = /\.(test|spec)\.tsx$/;
const UNIT_TEST_FILE = /\.(test|spec)\.ts$/;
const TESTING_LIBRARY_MODULES = [
  "@testing-library/react",
  "@testing-library/user-event",
];

const importsTestingLibrary = source =>
  TESTING_LIBRARY_MODULES.some(
    module => source === module || source.startsWith(`${module}/`)
  );

export default {
  meta: {
    type: "problem",
    docs: {
      description: "Disallow component tests on the frontend",
    },
    schema: [],
    messages: {
      noComponentTests:
        "Component tests are not allowed on the frontend; only unit tests of plain TypeScript logic are. Delete this file. Do not move it to a .ts file, rewrite it as another kind of test, or add it to eslint-suppressions.json. After deleting it, run `npx eslint . --prune-suppressions` in packages/web so the suppressions list shrinks.",
    },
  },
  create(context) {
    const report = node =>
      context.report({ node, messageId: "noComponentTests" });

    if (COMPONENT_TEST_FILE.test(context.filename)) {
      return { Program: report };
    }

    if (!UNIT_TEST_FILE.test(context.filename)) {
      return {};
    }

    let program;
    let reported = false;
    return {
      Program(node) {
        program = node;
      },
      ImportDeclaration(node) {
        if (!reported && importsTestingLibrary(node.source.value)) {
          reported = true;
          report(program);
        }
      },
    };
  },
};
