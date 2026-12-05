import { AppHeader, Badge, Button, PageShell } from "../../components/ui";
import { useState } from "react";
import { useNavigate } from "react-router";
import { PRODUCT_TERMS } from "../../productTerms";

const HOME_ENTRY_KEY = "dotty-home-entry";
type HomeEntry = "student" | "studio" | "teacher";

function readLastEntry(): HomeEntry | null {
  try {
    const value = localStorage.getItem(HOME_ENTRY_KEY);
    return value === "student" || value === "studio" || value === "teacher" ? value : null;
  } catch {
    // 隐私模式或站点数据被禁用时 localStorage 访问会直接抛异常；当作“没有记录”
    // 处理即可，不能让首页因此白屏。
    return null;
  }
}

function rememberEntry(entry: HomeEntry) {
  try {
    localStorage.setItem(HOME_ENTRY_KEY, entry);
  } catch {
    // 同上：写入失败不影响本次导航，只是下次访问不会有记忆效果。
  }
}

export function ProductHome() {
  const navigate = useNavigate();
  // 这是本机 Demo，学生和教师共用同一台机器：只高亮上次入口，从不自动跳转，
  // 保证另一入口随时可用。
  const [lastEntry] = useState<HomeEntry | null>(() => readLastEntry());

  const enterStudent = () => {
    rememberEntry("student");
    navigate("/learn");
  };
  const enterStudio = () => {
    rememberEntry("studio");
    navigate("/studio");
  };
  const enterTeacher = () => {
    rememberEntry("teacher");
    navigate("/teacher");
  };

  const teacherLastUsed = lastEntry === "studio" || lastEntry === "teacher";

  return (
    <PageShell className="product-home">
      <AppHeader subtitle="个人 AI 学习工具" actions={<Badge tone="brand">{PRODUCT_TERMS.demoBadge}</Badge>} />

      <section className="product-home-hero">
        <h1>选择你的使用入口</h1>
        <p>学生一键继续学习或拍题问 AI；教师在同一工作台完成教材制作、班级布置与学情查看。</p>
      </section>

      <section className="product-entry-grid" aria-label="产品入口">
        <article className={`product-entry-card student${lastEntry === "student" ? " last-entry" : ""}`}>
          <div className="entry-card-heading">
            <span className="entry-index">01</span>
            <span className="entry-status">学生入口</span>
            {lastEntry === "student" && <span className="entry-last-badge">上次从这里进入</span>}
          </div>
          <h2>学生学习空间</h2>
          <p>打开就能继续今天的学习，遇到不会的题直接拍照问 AI，错题与复习自动衔接。</p>
          <ul>
            <li>一键继续作业、课件与到期复习</li>
            <li>拍一题直接进 AI 辅导，无需填表</li>
            <li>自动出变式题验证掌握并排期复习</li>
          </ul>
          <Button onClick={enterStudent}>进入学生学习空间</Button>
        </article>

        <article className={`product-entry-card teacher${teacherLastUsed ? " last-entry" : ""}`}>
          <div className="entry-card-heading">
            <span className="entry-index">02</span>
            <span className="entry-status">教师工作台</span>
            {teacherLastUsed && <span className="entry-last-badge">上次从这里进入</span>}
          </div>
          <h2>备课、授课与班级管理</h2>
          <p>上传教材或试卷后由 AI 自动制作课件与练习，仅异常项需要处理；直接布置给班级并查看掌握分布。</p>
          <ul>
            <li>拖入 PDF 自动识别制作课件或试卷</li>
            <li>一键布置班级作业与个性化补弱卷</li>
            <li>实时查看学生完成率与知识点掌握</li>
          </ul>
          <div className="producer-entry-actions">
            <Button onClick={enterStudio}>打开我的教材</Button>
            <Button className="secondary-entry-button" onClick={enterTeacher}>班级与作业</Button>
          </div>
        </article>
      </section>
    </PageShell>
  );
}
