use serde::Serialize;

#[derive(Serialize, Default)]
pub struct Node {
    pub control_type: String,
    pub name: String,
    pub automation_id: String,
    pub class_name: String,
    pub bounds: Bounds,
    pub runtime_id: Option<Vec<i32>>,
    pub children: Vec<Node>,
}

#[derive(Serialize, Default)]
pub struct Bounds {
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
    pub width: i64,
    pub height: i64,
}

#[derive(Serialize)]
pub struct Tree {
    root: Node,
    node_count: usize,
    truncated: bool,
    warnings: Vec<Warning>,
}

#[derive(Serialize)]
struct Warning {
    code: &'static str,
    count: usize,
}

pub trait Walker {
    type Element;
    type Error;
    fn metadata(&self, element: &Self::Element) -> Result<Node, Self::Error>;
    fn first_child(&self, element: &Self::Element) -> Result<Option<Self::Element>, Self::Error>;
    fn next_sibling(&self, element: &Self::Element) -> Result<Option<Self::Element>, Self::Error>;
}

struct Reader<'a, W> {
    walker: &'a W,
    remaining: usize,
    node_count: usize,
    inaccessible: usize,
    truncated: bool,
}

impl<W: Walker> Reader<'_, W> {
    fn visit(&mut self, element: &W::Element, depth_left: usize) -> Option<Node> {
        // Like Python _TreeReader, charge every attempt, even for a broken provider.
        self.remaining -= 1;
        let Ok(mut node) = self.walker.metadata(element) else {
            self.inaccessible += 1;
            return None;
        };
        self.node_count += 1;
        let mut cursor = self.walker.first_child(element);
        while let Ok(Some(child)) = cursor {
            // Only an actual extra child or sibling signals truncation.
            if depth_left == 0 || self.remaining == 0 {
                self.truncated = true;
                return Some(node);
            }
            if let Some(child_node) = self.visit(&child, depth_left - 1) {
                node.children.push(child_node);
            }
            cursor = self.walker.next_sibling(&child);
        }
        if cursor.is_err() {
            self.inaccessible += 1;
        }
        Some(node)
    }
}

pub fn read<W: Walker>(
    walker: &W,
    root: &W::Element,
    max_depth: usize,
    max_nodes: usize,
) -> Option<Tree> {
    let mut reader = Reader {
        walker,
        remaining: max_nodes,
        node_count: 0,
        inaccessible: 0,
        truncated: false,
    };
    let root = reader.visit(root, max_depth)?;
    let mut warnings = Vec::new();
    if reader.inaccessible > 0 {
        warnings.push(Warning {
            code: "CONTROL_UNAVAILABLE",
            count: reader.inaccessible,
        });
    }
    Some(Tree {
        root,
        node_count: reader.node_count,
        truncated: reader.truncated,
        warnings,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    // Root 0 has children 1 and 2. Child 1 has a leaf 3.
    #[derive(Default)]
    struct Fake {
        broken: Option<u8>,
        failed_probes: bool,
        loop_siblings: bool,
    }

    impl Walker for Fake {
        type Element = u8;
        type Error = ();
        fn metadata(&self, &id: &u8) -> Result<Node, ()> {
            if self.broken == Some(id) {
                return Err(());
            }
            Ok(Node {
                name: id.to_string(),
                ..Node::default()
            })
        }
        fn first_child(&self, &id: &u8) -> Result<Option<u8>, ()> {
            match id {
                0 => Ok(Some(1)),
                1 if self.failed_probes => Err(()),
                1 => Ok(Some(3)),
                _ => Ok(None),
            }
        }
        fn next_sibling(&self, &id: &u8) -> Result<Option<u8>, ()> {
            match id {
                1 if self.loop_siblings => Ok(Some(1)),
                1 => Ok(Some(2)),
                2 if self.failed_probes => Err(()),
                _ => Ok(None),
            }
        }
    }

    #[test]
    fn exact_fit_and_extra_node_are_distinct() {
        let fake = Fake::default();
        for (depth, nodes, count, truncated) in [
            (0, 500, 1, true),
            (1, 500, 3, true),
            (2, 3, 3, true),
            (2, 4, 4, false),
        ] {
            let tree = read(&fake, &0, depth, nodes).unwrap();
            assert_eq!((tree.node_count, tree.truncated), (count, truncated));
            assert!(tree.warnings.is_empty());
            if depth == 2 {
                assert_eq!(tree.root.children[0].children[0].name, "3");
            }
        }
    }

    #[test]
    fn inaccessible_nodes_and_navigation_failures_are_counted() {
        let mut fake = Fake {
            broken: Some(0),
            ..Fake::default()
        };
        assert!(read(&fake, &0, 12, 500).is_none());
        fake.broken = Some(1);
        let tree = read(&fake, &0, 12, 500).unwrap();
        assert_eq!(tree.root.children[0].name, "2");
        assert_eq!(tree.warnings[0].count, 1);
        fake.broken = None;
        fake.failed_probes = true;
        let tree = read(&fake, &0, 12, 500).unwrap();
        assert_eq!(tree.node_count, 3);
        assert_eq!(tree.warnings[0].count, 2);
    }

    #[test]
    fn broken_sibling_cycles_exhaust_the_attempt_budget() {
        let fake = Fake {
            broken: Some(1),
            loop_siblings: true,
            ..Fake::default()
        };
        let tree = read(&fake, &0, 12, 500).unwrap();
        assert_eq!(tree.node_count, 1);
        assert_eq!(tree.warnings[0].count, 499);
        assert!(tree.truncated);
    }
}
