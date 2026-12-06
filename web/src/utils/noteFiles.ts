// 缩略版笔记的文件名后缀，与 src/course2md/util/note_files.py 的 BRIEF_SUFFIX 保持一致。
const BRIEF_SUFFIX = "_缩略笔记.md";

/** 是不是缩略版笔记，其余笔记都按详细版处理。 */
export function isBriefNote(name: string | null | undefined): boolean {
  return !!name && name.endsWith(BRIEF_SUFFIX);
}
