import { RuleTester } from "eslint";
import tseslint from "typescript-eslint";
import { describe, it } from "vitest";
import rule from "./no-component-tests.js";

RuleTester.describe = describe;
RuleTester.it = it;

const ruleTester = new RuleTester({
  languageOptions: {
    parser: tseslint.parser,
    parserOptions: { ecmaFeatures: { jsx: true } },
  },
});

const error = { messageId: "noComponentTests", type: "Program" };

ruleTester.run("no-component-tests", rule, {
  valid: [
    {
      filename: "src/util/format.test.ts",
      code: 'import { format } from "./format";\nit("formats", () => expect(format(1)).toBe("1"));',
    },
    {
      filename: "src/components/Button.tsx",
      code: 'import { render } from "@testing-library/react";\nexport const Button = () => <button />;',
    },
  ],
  invalid: [
    {
      filename: "src/components/Button.test.tsx",
      code: 'it("renders", () => {});',
      errors: [error],
    },
    {
      filename: "src/components/Button.spec.tsx",
      code: 'it("renders", () => {});',
      errors: [error],
    },
    {
      filename: "src/hooks/useThing.test.ts",
      code: 'import { renderHook } from "@testing-library/react";\nimport { act } from "@testing-library/react";\nit("renders", () => {});',
      errors: [error],
    },
    {
      filename: "src/hooks/useThing.spec.ts",
      code: 'import userEvent from "@testing-library/user-event";\nit("clicks", () => {});',
      errors: [error],
    },
  ],
});
