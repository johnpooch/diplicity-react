import { RuleTester } from "eslint";
import tseslint from "typescript-eslint";
import { describe, it } from "vitest";
import rule from "./no-success-toast.js";

RuleTester.describe = describe;
RuleTester.it = it;

const ruleTester = new RuleTester({
  languageOptions: {
    parser: tseslint.parser,
  },
});

const error = { messageId: "noSuccessToast", type: "MemberExpression" };

ruleTester.run("no-success-toast", rule, {
  valid: [
    'import { toast } from "sonner";\ntoast.error("Failed to create");',
    'import { toast } from "sonner";\ntoast("Link copied", { action: { label: "Undo", onClick } });',
    'import { toast } from "./toast";\ntoast.success("Created");',
    "const toast = { success: () => {} };\ntoast.success();",
  ],
  invalid: [
    {
      code: 'import { toast } from "sonner";\ntoast.success("Created");',
      errors: [error],
    },
    {
      code: 'import { toast as notify } from "sonner";\nnotify.success("Created");',
      errors: [error],
    },
    {
      code: 'import { toast } from "sonner";\npromise.then(toast.success);',
      errors: [error],
    },
  ],
});
