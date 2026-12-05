import type { ReactNode } from "react";
import { AppHeader, Navigation } from "../../components/ui";
import "./materials.css";

const TEACHER_WORKSPACE_NAV_ITEMS = [
  { to: "/studio", label: "教材与课件" },
  { to: "/teacher", label: "班级与作业" },
] as const;

export function TeacherWorkspaceNav() {
  return <Navigation items={TEACHER_WORKSPACE_NAV_ITEMS} label="教师工作台导航" className="teacher-workspace-nav" />;
}

export function MaterialsHeader({ backTo, backLabel, subtitle, actions }: {
  backTo: string; backLabel: string; subtitle: string; actions?: ReactNode;
}) {
  return <AppHeader backTo={backTo} backLabel={backLabel} subtitle={subtitle} actions={actions} className="materials-header" />;
}
