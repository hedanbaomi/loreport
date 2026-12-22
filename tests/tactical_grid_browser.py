"""Offline Chrome checks for the projected map, hand-drawn strokes and receipts."""

from pathlib import Path

from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"


def serve(route):
    path = route.request.url.removeprefix("http://localhost/")
    if not path:
        return route.fulfill(
            content_type="text/html",
            body="""
          <!doctype html><link rel="stylesheet" href="/v3/css/tactical.css">
          <style>.tac-field {height: 560px}</style><main></main>""",
        )
    file = (WEB / path).resolve()
    if file.is_relative_to(WEB) and file.is_file():
        return route.fulfill(path=file)
    return route.abort()


def check(page):
    page.route("**/*", serve)
    page.goto("http://localhost/")
    page.evaluate("""async () => {
      const { mountBoard } = await import("/v3/js/tactical-board.js");
      const { gridFor } = await import("/v3/js/tactical-grid.js");
      const token = { id:"p", name:"P", size:1, at:"A1", art:"pin" };
      const tactical = { rows:[".....",".....",".....","....."], legend:{}, diagonal:true };
      const scene = { id:"test", tactical, tokens:[token] };
      const assert = x => { if (!x) throw new Error("route mismatch"); };
      const large = {...token, size:2};
      const grid = gridFor({ ...scene, tactical:{...tactical,rows:["..~.#",".....","....?","....."]},
        tokens:[large, {...token, id:"b", at:"D3"}] }, [{cells:["B4"]}]);
      assert(grid.trace(large, ["B1","B2","B3"]).cost === 5);
      for (const ids of [["A1"],["C1"],["B1","C2"],["B1","C1","D1"],["A2","A3","A4"]]) {
        assert(grid.trace(large, ids) === null);
      }
      for (const route of grid.routes(large).values()) {
        assert(grid.trace(large, route.path.map(c=>c.id)).cost === route.cost);
      }
      for (const diagonal of [false,true]) {
        const g = gridFor({ ...scene, tactical:{...tactical, diagonal} });
        assert(Boolean(g.trace(token, ["B2"])) === diagonal);
      }
      const corner = gridFor({ ...scene, tactical:{...tactical, rows:[".#",".."]} });
      assert(!corner.trace(token, ["B2"]) && corner.routes(token).get(corner.at(1,1)).cost === 2);
      window.picks = [];
      window.board = mountBoard(document.querySelector("main"), (cell,opt)=>picks.push([cell.id,!!opt?.drag]));
      window.show = (at,motion) => {
        const t = {...token, at, motion};
        const g = board.update({...scene,tokens:[t]}, {game:{}, seats:[]});
        board.preview(t,null,g.routes(t));
      };
      show("A1",{id:"old",from:"A2",route:["A1"]});
      board.setDrawing(true);
      window.anim = () => document.querySelector(".tac-unit").getAnimations();
    }""")
    assert page.evaluate("anim().length") == 0

    def center(cell):
        return page.locator(f'.tac-tile[data-cell="{cell}"]').evaluate("""el => {
          const b = el.getBoundingClientRect(); return [b.x+b.width/2,b.y+b.height/2];
        }""")

    page.mouse.move(*center("A1"))
    page.mouse.down()
    page.mouse.move(*center("E1"))
    page.mouse.up()
    page.touchscreen.tap(*center("E2"))
    assert page.evaluate("picks") == [
        [s, True] for s in ["A1", "B1", "C1", "D1", "E1", "E2"]
    ]
    touch = page.context.new_cdp_session(page)
    for event, cell in [("touchStart", "E2"), ("touchMove", "A2"), ("touchEnd", None)]:
        points = [dict(zip(("x", "y"), center(cell)))] if cell else []
        touch.send("Input.dispatchTouchEvent", {"type": event, "touchPoints": points})
    assert page.evaluate("picks.slice(-5)") == [
        [s, True] for s in ["E2", "D2", "C2", "B2", "A2"]
    ]
    before = page.locator(".tac-plane").bounding_box()["width"]
    page.get_by_role("button", name="放大").click()
    assert page.locator(".tac-plane").bounding_box()["width"] > before
    page.mouse.move(*center("A1"))
    page.mouse.down()
    page.mouse.move(*center("D4"))
    page.mouse.up()
    assert page.evaluate("picks.slice(-4)") == [
        [s, True] for s in ["A1", "B2", "C3", "D4"]
    ]
    page.evaluate("board.setDrawing(false)")
    page.mouse.click(*center("D2"))
    assert page.evaluate("picks.at(-1)") == ["D2", False]
    assert page.evaluate("""() => {
      const receipt = {id:"new",from:"A1",route:["B1","B2","C2"]};
      show("C2",receipt);
      const walk = anim()[0];
      const points = walk.effect.getKeyframes().map(k => [k.left,k.top]);
      show("C2",receipt);
      if (anim()[0] !== walk) throw new Error("restarted");
      show("D2",{id:"next",from:"C2",route:["D2"]});
      if (walk.playState !== "idle" || anim().length !== 1) throw new Error("overlap");
      show("E2");
      if (anim().length) throw new Error("missing receipt");
      show("D2",{id:"stale",from:"C2",route:["D2"]});
      if (anim().length) throw new Error("stale receipt");
      return points;
    }""") == [
        ["282px", "148px"],
        ["346px", "180px"],
        ["282px", "212px"],
        ["346px", "244px"],
    ]
    page.emulate_media(reduced_motion="reduce")
    assert (
        page.evaluate('show("C2",{id:"r",from:"D2",route:["C2"]}); anim().length') == 0
    )
    page.emulate_media(reduced_motion="no-preference")
    assert (
        page.evaluate(
            'show("D2",{id:"q",from:"C2",route:["D2"]}); board.destroy(); anim().length'
        )
        == 0
    )


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        check(browser.new_page(has_touch=True))
        browser.close()
        print("PASS tactical grid")
