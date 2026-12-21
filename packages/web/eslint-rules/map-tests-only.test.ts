import { RuleTester } from "eslint";
import tseslint from "typescript-eslint";
import { describe, it } from "vitest";
import rule from "./map-tests-only.js";

RuleTester.describe = describe;
RuleTester.it = it;

const ruleTester = new RuleTester({
  languageOptions: {
    parser: tseslint.parser,
  },
});

const error = { messageId: "mapTestsOnly", type: "Program" };
const code = 'it("works", () => {});';

ruleTester.run("map-tests-only", rule, {
  valid: [
    { filename: "src/components/GameMapCanvas/decimate.test.ts", code },
    { filename: "src/components/InteractiveMap/orderGeometry.test.ts", code },
    { filename: "src/components/InteractiveMap/svg/path.spec.ts", code },
    { filename: "eslint-rules/map-tests-only.test.ts", code },
    { filename: "src/utils/refreshOrders.ts", code },
  ],
  invalid: [
    { filename: "src/utils/refreshTakenSeat.test.ts", code, errors: [error] },
    { filename: "src/util.spec.ts", code, errors: [error] },
    { filename: "capacitor.config.test.ts", code, errors: [error] },
    {
      filename: "src/components/InteractiveMapLegend.test.ts",
      code,
      errors: [error],
    },
  ],
});
