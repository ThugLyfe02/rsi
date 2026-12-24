wit_bindgen::generate!();
struct Router;
impl Guest for Router {
    fn route(policy: u32, bucket: u32) -> bool {
        bucket < 16 && policy <= 65535 && policy & (1 << bucket) != 0
    }
}
export!(Router);
