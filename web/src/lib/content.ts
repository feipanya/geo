// 内容与发布共用的中文名：发布平台（publish_account / article_url / owned_domain 的 platform_type）与文章状态
export const PUBLISH_PLATFORM: Record<string, string> = {
  wechat_mp: "公众号", zhihu: "知乎", baijiahao: "百家号", toutiao: "头条", official_site: "官网", bilibili: "B 站专栏", other: "其他",
};

export const REPORT_STATUS: Record<string, string> = {
  generating: "起草中", draft: "草稿", reviewed: "已审", published: "已发布", failed: "起草失败",
};

export const ARTICLE_STATUS: Record<string, string> = {
  draft: "草稿", pending_review: "待审核", approved: "审核通过", rejected: "被打回",
  scheduled: "已排期", publishing: "发布中", published: "已发布", failed: "发布失败",
};
