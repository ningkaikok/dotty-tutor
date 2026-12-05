// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { TutorInputComposer } from "./TutorInputComposer";

afterEach(cleanup);

it("user Given an answer being written When pressing Cmd or Ctrl + Enter Then it sends the answer once", () => {
  const onSubmit = vi.fn();
  render(<TutorInputComposer value="先比较大小" onChange={() => {}} onPhoto={() => {}} onSubmitShortcut={onSubmit} onCanvasChange={() => {}} />);
  const input = screen.getByLabelText("继续回答或描述你的想法");

  fireEvent.keyDown(input, { key: "Enter" });
  expect(onSubmit).not.toHaveBeenCalled();

  fireEvent.keyDown(input, { key: "Enter", metaKey: true });
  fireEvent.keyDown(input, { key: "Enter", ctrlKey: true });
  expect(onSubmit).toHaveBeenCalledTimes(2);
});

it("user Given a composer while a reply is being sent When pressing Cmd + Enter Then it does not send again", () => {
  const onSubmit = vi.fn();
  render(<TutorInputComposer value="先比较大小" disabled onChange={() => {}} onPhoto={() => {}} onSubmitShortcut={onSubmit} onCanvasChange={() => {}} />);

  fireEvent.keyDown(screen.getByLabelText("继续回答或描述你的想法"), { key: "Enter", metaKey: true });
  expect(onSubmit).not.toHaveBeenCalled();
});
