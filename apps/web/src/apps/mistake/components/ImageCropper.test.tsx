// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ImageCropper, type CropSelection } from "./ImageCropper";

beforeEach(() => {
  vi.stubGlobal("URL", {
    createObjectURL: vi.fn(() => "blob:mock-preview"),
    revokeObjectURL: vi.fn(),
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("user Given a photo in the cropper When dragging the top-left handle and resetting Then the crop selection updates and clears", () => {
  const file = new File(["img"], "mistake.png", { type: "image/png" });
  const changes: CropSelection[] = [];
  const { container, rerender } = render(
    <ImageCropper
      file={file}
      selection={{ top: 0, right: 0, bottom: 0, left: 0 }}
      onChange={(next) => changes.push(next)}
    />,
  );
  const stage = container.querySelector(".crop-image-stage")!;
  vi.spyOn(stage, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, right: 200, bottom: 200, width: 200, height: 200, x: 0, y: 0, toJSON: () => ({}),
  });

  const handle = screen.getByTestId("crop-handle-nw");
  fireEvent.pointerDown(handle, { clientX: 0, clientY: 0, pointerId: 1 });
  fireEvent.pointerMove(handle, { clientX: 20, clientY: 40, pointerId: 1 });
  fireEvent.pointerUp(handle, { pointerId: 1 });

  expect(changes[changes.length - 1]).toEqual({ top: 20, right: 0, bottom: 0, left: 10 });

  rerender(
    <ImageCropper
      file={file}
      selection={{ top: 20, right: 0, bottom: 0, left: 10 }}
      onChange={(next) => changes.push(next)}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "重置裁切" }));
  expect(changes[changes.length - 1]).toEqual({ top: 0, right: 0, bottom: 0, left: 0 });
});
