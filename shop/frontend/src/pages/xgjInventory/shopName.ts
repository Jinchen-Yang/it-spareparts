import type { ShopOption } from "../../api/xgj-listings";

function registeredName(shop: ShopOption) {
  const name = shop.name?.trim();
  return name && name !== shop.login ? name : undefined;
}

// 旧接口可能用登录名填充空店名。挂牌名称只用于它自己的店铺。
export function shopName(
  shops: readonly ShopOption[] = [],
  login: string,
  listing?: { shop?: string; shop_name?: string },
): string {
  const shop = shops.find(s => s.login === login);
  const name = shop && registeredName(shop);
  const listed = listing?.shop === login ? listing.shop_name?.trim() : undefined;
  if (!name && listed && listed !== login) return listed;
  if (!shop) return "店名暂缺";

  // 同名店按登录名排序编号，切换默认店或接口重排不改变序号。
  const label = name ?? "未命名店铺";
  const matches = shops.filter(s => registeredName(s) === name);
  if (matches.length < 2) return label;
  const index = matches.filter(s => s.login < login).length + 1;
  return `${label}（${index}）`;
}
